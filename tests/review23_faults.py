"""Linux only. Run once per empty, private 256 MiB tmpfs in a disposable container."""

import errno
import multiprocessing
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from app.core.config import Settings
from app.engine import Engine

ROOT = Path("/fault")
MIB = 1024**2
DB = ROOT / "data/engine.db"


def check_mount():
    if (
        not __debug__
        or sys.platform != "linux"
        or os.geteuid() == 0
        or not Path("/.dockerenv").is_file()
    ):
        raise RuntimeError("Requires an unprivileged disposable Linux container")
    mounts = [
        r.split()
        for r in Path("/proc/self/mountinfo").read_text().splitlines()
        if r.split()[4] == "/fault"
    ]
    assert len(mounts) == 1 and mounts[0][mounts[0].index("-") + 1] == "tmpfs"
    assert (
        int(Path("/proc/self/status").read_text().split("CapEff:")[1].split()[0], 16)
        == 0
    )
    fs = os.statvfs(ROOT)
    assert fs.f_blocks * fs.f_frsize == 256 * MIB
    assert ROOT.resolve() == ROOT and not list(ROOT.iterdir())


def engine():
    return Engine(
        Settings(
            data_dir=str(ROOT / "data"),
            plugin_dir=str(ROOT / "plugins"),
            database_url="sqlite:///" + str(DB),
            log_level="ERROR",
        )
    )


def operation(case, pipe):
    e = engine()
    service = e.artifact_service
    aid = service.store("target", b"target")["artifact_id"]
    other = service.store("other", b"other")["artifact_id"]

    def pause():
        pipe.send((case, aid, other))
        assert pipe.recv() == "go"

    if case == "stream":
        from support import simple_log_task

        e.task_service.create_task(simple_log_task())
        e.task_service.publish("test_log", "1.0.0")
        rid = e.run_service.create_run_from_task("test_log", "1.0.0", {})["run"][
            "run_id"
        ]
        assert e.backend.claim_job("producer", 60)
        with e.db.transaction() as conn:
            e.backend.streams.open(
                conn,
                {"run_id": rid, "trigger_ref": "route"},
                {"body_mode": "sse", "meta": {"options": {}}},
                time.time(),
            )
            conn.exec_driver_sql("UPDATE stream_sessions SET last_data_at=0")
    if case == "ack":
        remove = service.remove_file

        def gated(key):
            remove(key)
            pause()

        service.remove_file = gated
    else:
        pause()
    if case == "denied":
        parent = Path(service._file_path(aid)).parent
        assert parent.stat().st_uid == os.geteuid()
        parent.chmod(0o555)
        remove = service.remove_file

        def observe(key):
            try:
                remove(key)
            except OSError as exc:
                pipe.send(exc.errno)
                raise

        service.remove_file = observe
    try:
        if case == "stream":
            e.backend.streams.sweep()
        else:
            service.delete_artifact(aid)
    except Exception as exc:
        cause = getattr(exc, "orig", exc)
        pipe.send(
            (getattr(cause, "sqlite_errorcode", None), getattr(cause, "errno", None))
        )
    finally:
        if case == "denied":
            parent.chmod(0o700)


def trial(case):
    check_mount()
    assert case in ("stream", "intent", "ack", "denied")
    reserve = ROOT / "reserve"
    reserve.write_bytes(b"r" * (16 * MIB))
    assert reserve.stat().st_blocks * 512 >= 16 * MIB
    ctx = multiprocessing.get_context("fork")
    parent, child = ctx.Pipe()
    proc = ctx.Process(target=operation, args=(case, child))
    proc.start()
    child.close()
    try:
        assert parent.poll(30)
        marker, aid, other = parent.recv()
        assert marker == case
        if case != "denied":
            with closing(sqlite3.connect(DB)) as db:
                assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (
                    0,
                    0,
                    0,
                )
                assert Path(str(DB) + "-wal").stat().st_size == 0
            with (ROOT / "fill").open("xb", buffering=0) as f:
                try:
                    for _ in range(257):
                        f.write(b"x" * MIB)
                except OSError as exc:
                    assert exc.errno == errno.ENOSPC
            assert os.statvfs(ROOT).f_bavail == 0
        parent.send("go")
        assert parent.poll(30)
        result = parent.recv()
        print(case, result, flush=True)
        if case == "denied":
            assert result == errno.EACCES
        else:
            assert result[0] == sqlite3.SQLITE_FULL or result[1] == errno.ENOSPC
        proc.join(10)
        assert proc.exitcode == 0
    finally:
        reserve.unlink()
        if proc.is_alive():
            proc.kill()
            proc.join()
    for n in range(2):
        e = engine()
        a = e.artifact_service
        assert Path(a._file_path(other)).read_bytes() == b"other"
        with e.db.read() as c:
            assert c.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
            pending = c.exec_driver_sql(
                "SELECT count(*) FROM artifact_unlinks"
            ).scalar()
            assert pending == int(n == 0 and case in ("ack", "denied"))
            if case == "stream" and not n:
                assert (
                    c.exec_driver_sql("SELECT state FROM stream_sessions").scalar()
                    == "OPEN"
                )
        if case == "intent" and not n:
            assert a.read(aid) == b"target"
            a.delete_artifact(aid)
        if case == "stream":
            e.backend.streams.sweep()
        a.sweep()
        with e.db.read() as c:
            assert (
                c.exec_driver_sql("SELECT count(*) FROM artifact_unlinks").scalar() == 0
            )
            assert c.exec_driver_sql(
                "SELECT count(*) FROM management_audit WHERE action='ARTIFACT_DELETE'"
            ).scalar() == int(case != "stream")
            if case == "stream":
                assert (
                    c.exec_driver_sql("SELECT status FROM runs").scalar()
                    == "interrupted"
                )
                assert (
                    c.exec_driver_sql(
                        "SELECT count(*) FROM stream_events WHERE event_name='stream_error'"
                    ).scalar()
                    == 1
                )
                assert (
                    c.exec_driver_sql("SELECT status FROM execution_jobs").scalar()
                    == "cancelled"
                )
                assert (
                    c.exec_driver_sql(
                        "SELECT count(*) FROM execution_events WHERE event_type='RUN_INTERRUPTED'"
                    ).scalar()
                    == 1
                )
                assert (
                    c.exec_driver_sql(
                        "SELECT count(*) FROM notification_deliveries"
                    ).scalar()
                    == 0
                )
            else:
                assert not Path(a._file_path(aid)).exists()
        e.db.dispose()
        print("reopen", n + 1, "ok")


if __name__ == "__main__":
    trial(sys.argv[1])
