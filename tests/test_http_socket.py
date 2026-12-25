import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from conftest import build_settings
from app.main import create_app
from support import publish, upload_plugin


def test_socket_delivery(tmp_path, monkeypatch):
    from app.streams import Writer

    acknowledged = threading.Event()
    send = Writer.send

    async def gated(self, event, data):
        await send(self, event, data)
        if "Hello" in str(data):
            assert await asyncio.to_thread(acknowledged.wait, 3), "client did not see first data"

    monkeypatch.setattr(Writer, "send", gated)
    root = Path(__file__).resolve().parents[1] / "docs/examples/response-kit"
    app = create_app(build_settings(str(tmp_path)))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", loop="asyncio"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                time.sleep(0.01)
            assert server.started
            with httpx.Client(
                base_url="http://127.0.0.1:" + str(sock.getsockname()[1]), trust_env=False
            ) as client:
                upload_plugin(client, (root / "response_kit.zip").read_bytes()).raise_for_status()
                client.post("/plugins/response_kit/versions/1.0.0/enable").raise_for_status()
                for mode in ("stream", "sse"):
                    publish(client, json.loads((root / (mode + ".json")).read_text()))
                    client.post(
                        "/routes", json=json.loads((root / (mode + ".route.json")).read_text())
                    ).raise_for_status()
                    acknowledged.clear()
                    start = time.monotonic()
                    with client.stream("POST", "/webhooks/demo/" + mode) as r:
                        r.raise_for_status()
                        chunks = r.iter_bytes()
                        first = next(part for part in chunks if b"Hello" in part)
                        arrived = time.monotonic()
                        acknowledged.set()
                        rest = b"".join(chunks)
                        print(
                            mode,
                            "first",
                            round(arrived - start, 3),
                            "end",
                            round(time.monotonic() - start, 3),
                        )
                        assert b"world" in rest
                        assert first + rest == b"Hello world" if mode == "stream" else b"event: done" in rest
        finally:
            server.should_exit = True
            thread.join(5)


def test_kill_open_streams(tmp_path):
    """Kill a disposable server after both producers commit their first write."""
    import os
    import sys
    import subprocess
    import sqlite3
    from contextlib import contextmanager, ExitStack

    root = Path(__file__).resolve().parents[1] / "docs/examples/response-kit"
    db = tmp_path / "data" / "engine.db"
    env = {k: v for k, v in os.environ.items() if not k.startswith("ENGINE_")}
    env.update(
        ENGINE_DATA_DIR=str(tmp_path / "data"),
        ENGINE_PLUGIN_DIR=str(tmp_path / "plugins"),
        ENGINE_DATABASE_URL="sqlite:///" + str(db),
        ENGINE_LOG_LEVEL="WARNING",
    )
    code = """
import asyncio, socket, sys, uvicorn
from app.main import app
from app.streams import Writer
original = Writer.send
async def pause(self,event,data):
    await original(self,event,data)
    await asyncio.Event().wait()
Writer.send = pause
sock = socket.socket(fileno=int(sys.argv[1]))
uvicorn.Server(uvicorn.Config(app,log_level="warning")).run(sockets=[sock])
"""

    @contextmanager
    def server():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            fd = sock.fileno()
            with subprocess.Popen([sys.executable, "-c", code, str(fd)], env=env, pass_fds=(fd,)) as proc:
                try:
                    with httpx.Client(
                        base_url="http://127.0.0.1:" + str(sock.getsockname()[1]), trust_env=False
                    ) as client:
                        for _ in range(250):
                            assert proc.poll() is None
                            try:
                                if client.get("/readyz").status_code == 200:
                                    break
                            except httpx.ConnectError:
                                pass
                            time.sleep(0.02)
                        else:
                            raise AssertionError("disposable server did not start")
                        yield client, proc
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(timeout=5)

    with server() as (client, proc), ExitStack() as stack:
        readers = []  # Keep both transports alive until the process is killed.
        upload_plugin(client, (root / "response_kit.zip").read_bytes()).raise_for_status()
        client.post("/plugins/response_kit/versions/1.0.0/enable").raise_for_status()
        for mode in ("stream", "sse"):
            publish(client, json.loads((root / (mode + ".json")).read_text()))
            client.post(
                "/routes", json=json.loads((root / (mode + ".route.json")).read_text())
            ).raise_for_status()
            r = stack.enter_context(
                client.stream("POST", "/webhooks/demo/" + mode, headers={"Idempotency-Key": mode})
            )
            r.raise_for_status()
            readers.append(r.iter_bytes())
            assert next(chunk for chunk in readers[-1] if b"Hello" in chunk)
        sid, token = r.headers["X-DuraCron-Stream-ID"], r.headers["X-DuraCron-Resume-Token"]
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT count(*) FROM stream_sessions WHERE state='OPEN'").fetchone() == (2,)
            assert conn.execute("SELECT sum(cancel_requested) FROM runs").fetchone() == (0,)
        proc.kill()
        proc.wait(timeout=5)
    with server() as (client, _):
        response = client.get("/webhook-streams/" + sid, headers={"X-DuraCron-Resume-Token": token})
        assert response.text.count("event: delta") == 1, response.text
        assert response.text.count("event: stream_error") == 1 and "STREAM_INTERRUPTED" in response.text
        assert client.post("/webhooks/demo/stream", headers={"Idempotency-Key": "stream"}).status_code == 409
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT status FROM runs").fetchall() == [("interrupted",)] * 2
