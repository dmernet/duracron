"""Linux Q3 load driver. Use a disposable checkout with test dependencies."""

import asyncio
import json
import multiprocessing
import os
import socket
import sqlite3
import statistics
import tempfile
import time
from contextlib import closing
from pathlib import Path

import httpx
import uvicorn

from scripts.review22_benchmark import build_settings, seed_history
from tests.support import simple_log_task, zip_bytes, publish, upload_plugin
from app.stats import run_retention


def contention(path, stop):
    with closing(sqlite3.connect(path, timeout=1)) as db:
        while not stop.wait(5):
            try:
                db.execute("BEGIN IMMEDIATE")
                time.sleep(0.05)
                db.rollback()
                print("helper", time.monotonic(), "rollback", flush=True)
            except sqlite3.OperationalError as exc:
                print("helper", time.monotonic(), exc.sqlite_errorcode, flush=True)


def sample():
    fields = {
        k: v.strip()
        for k, v in (
            line.split(":", 1)
            for line in Path("/proc/self/status").read_text().splitlines()
        )
    }
    result = [
        int(fields["VmRSS"].split()[0]) * 1024,
        len(os.listdir("/proc/self/fd")),
        int(fields["Threads"]),
    ]
    print("resources", time.monotonic(), os.getpid(), result, flush=True)
    return result


def install(base):
    root = Path("docs/examples/response-kit")
    manifest = json.loads((root / "plugin/manifest.json").read_text())
    manifest.pop("resources")
    manifest.pop("public_assets")
    manifest["methods"] = manifest["methods"][:1]
    manifest["methods"][0]["timeout"] = 60
    code = """
async def generate(ctx, inputs):
    if ctx.stream.mode=='sse':
        for n in range(1,21):
            await ctx.sleep(1)
            await ctx.stream.emit('item',n)
    else:
        for _ in range(256):
            await ctx.stream.write(b'x'*65536)
    return {}
"""
    with httpx.Client(base_url=base, trust_env=False, timeout=60) as client:
        upload_plugin(
            client,
            zip_bytes(
                {
                    "manifest.json": json.dumps(manifest),
                    "__init__.py": "",
                    "demo.py": code,
                }
            ),
        ).raise_for_status()
        client.post("/plugins/response_kit/versions/1.1.0/enable").raise_for_status()
        for mode in ("sse", "stream"):
            publish(client, json.loads((root / (mode + ".json")).read_text()))
            client.post(
                "/routes", json=json.loads((root / (mode + ".route.json")).read_text())
            ).raise_for_status()


def reader(base, sse):
    with httpx.Client(base_url=base, trust_env=False, timeout=60) as client:
        mode = "sse" if sse else "stream"
        with client.stream("POST", "/webhooks/demo/" + mode) as response:
            response.raise_for_status()
            if not sse:
                assert next(response.iter_bytes())
                time.sleep(11)
                return
            sid = response.headers["X-DuraCron-Stream-ID"]
            headers = {
                "Last-Event-ID": "5",
                "X-DuraCron-Resume-Token": response.headers["X-DuraCron-Resume-Token"],
            }
            ids = []
            for line in response.iter_lines():
                if line.startswith("id: "):
                    ids.append(int(line[4:]))
                if len(ids) == 5 and line == "":
                    break
        assert ids == list(range(1, 6))
        time.sleep(3)
        with client.stream("GET", "/webhook-streams/" + sid, headers=headers) as r:
            r.raise_for_status()
            lines = list(r.iter_lines())
            assert [int(x[4:]) for x in lines if x.startswith("id: ")] == list(
                range(6, 22)
            )
            assert [
                int(x[6:]) for x in lines if x.startswith("data: ") and x[6:].isdigit()
            ] == list(range(6, 21))
            assert "event: done" in lines


async def batch(engine):
    def submit(i):
        return [
            engine.run_service.create_run_from_task(
                "bench", "1.0.0", {"n": i * 15 + j}
            )["run"]["run_id"]
            for j in range(15)
        ]

    ids = sum(
        await asyncio.gather(*(asyncio.to_thread(submit, i) for i in range(4))), []
    )
    assert len(set(ids)) == 60

    def count():
        with engine.db.read() as c:
            return c.exec_driver_sql(
                "SELECT count(DISTINCT run_id),count(*) FROM execution_events WHERE event_type='RUN_SUCCEEDED' AND run_id IN ("
                + ",".join("?" * 60)
                + ")",
                tuple(ids),
            ).one()

    async with asyncio.timeout(60):
        while await asyncio.to_thread(count) != (60, 60):
            await asyncio.sleep(0.02)
    await asyncio.to_thread(
        run_retention, engine.db, engine.settings, engine.artifact_service
    )


async def load(engine, base, seconds):
    ctx = multiprocessing.get_context("spawn")
    stop = ctx.Event()
    proc = ctx.Process(target=contention, args=(engine.db.path, stop))
    proc.start()
    start = time.monotonic()
    deadline = start + seconds
    next_sample = start
    next_reader = start + 30
    batches = 0
    pending = set()

    async def list_runs():
        while time.monotonic() < deadline:
            await asyncio.to_thread(engine.run_service.list_runs, page=1, page_size=20)
            await asyncio.sleep(0.02)

    listing = asyncio.create_task(list_runs())
    current = None
    try:
        while time.monotonic() < deadline:
            now = time.monotonic()
            if current is None or current.done():
                if current:
                    current.result()
                    batches += 1
                current = asyncio.create_task(batch(engine))
            if now >= next_sample:
                sample()
                next_sample += 10
            if now >= next_reader:
                for mode in (True, False):
                    pending.add(
                        asyncio.create_task(asyncio.to_thread(reader, base, mode))
                    )
                next_reader += 30
            for t in list(pending):
                if t.done():
                    t.result()
                    pending.remove(t)
            await asyncio.sleep(0.01)
    finally:
        stop.set()
        await asyncio.to_thread(proc.join, 5)
        if proc.is_alive():
            proc.kill()
            proc.join()
    assert proc.exitcode == 0
    async with asyncio.timeout_at(
        asyncio.get_running_loop().time() + max(0, deadline + 60 - time.monotonic())
    ):
        await asyncio.gather(current, listing, *pending)
        streams = engine.backend.streams
        while (
            streams.attached
            or streams.queues
            or await asyncio.to_thread(streams.active)
        ):
            await asyncio.sleep(0.05)
    print("completed", 60 * (batches + 1), "load_seconds", seconds, flush=True)
    begin = time.monotonic()
    samples = []
    for offset in range(0, 60, 10):
        await asyncio.sleep(max(0, begin + offset - time.monotonic()))
        samples.append(sample())
    await asyncio.sleep(max(0, begin + 60 - time.monotonic()))
    return [statistics.median(col) for col in zip(*samples)]


async def main():
    from app.main import create_app
    from app.streams import Writer

    if not __debug__ or not Path("/proc/self/status").exists():
        raise RuntimeError("Use a Linux QA host with assertions enabled")
    with tempfile.TemporaryDirectory() as d, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        settings = build_settings(
            d,
            worker_count=2,
            max_concurrent_runs=200,
            heartbeat_seconds=0.05,
            lease_seconds=2,
            recovery_interval_seconds=0.5,
            run_retention_days=1,
            response_timeout_seconds=60,
        )
        app = create_app(settings)
        engine = app.state.engine
        seed_history(engine, 50000, time.time())
        engine.task_service.create_task(simple_log_task("bench"))
        engine.task_service.publish("bench", "1.0.0")
        original = Writer.append
        peak = 0

        def measured(writer, event, data):
            nonlocal peak
            result = original(writer, event, data)
            if not event:
                with writer.service.lock:
                    peak = max(peak, writer.queue.ready + writer.queue.reserved)
            return result

        Writer.append = measured
        renew = engine.backend.renew_lease

        def traced(*args):
            timestamp = time.monotonic()
            ok = renew(*args)
            print("renew", timestamp, args[0], ok, flush=True)
            return ok

        engine.backend.renew_lease = traced
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", access_log=False)
        )
        worker = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if worker.done():
                    raise RuntimeError("Startup failed")
                await asyncio.sleep(0.01)
            await asyncio.to_thread(install, base)
            early = await load(engine, base, 900)
            late = await load(engine, base, 6300)
            print("medians", early, late, "raw_queue_peak", peak)
            assert 0 < peak <= settings.stream_limits["stream_raw_queue_bytes"]
            assert (
                late[0] <= 1.2 * early[0]
                and late[1] <= early[1] + 2
                and late[2] <= early[2] + 2
            )
            with engine.db.read() as c:
                assert not c.exec_driver_sql(
                    "SELECT 1 FROM execution_jobs WHERE attempts>1 LIMIT 1"
                ).first()
                assert not c.exec_driver_sql(
                    "SELECT 1 FROM execution_events WHERE event_type='JOB_LEASE_EXPIRED' LIMIT 1"
                ).first()
        finally:
            server.should_exit = True
            await worker
            Writer.append = original


if __name__ == "__main__":
    asyncio.run(main())
