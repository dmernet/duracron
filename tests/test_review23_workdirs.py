import os
from pathlib import Path

import pytest


def test_private_root(settings):
    settings.ensure_dirs()
    root = Path(settings.script_workdir)
    assert root.stat().st_mode & 0o7777 == 0o700
    root.chmod(0o755)
    with pytest.raises(ValueError):
        settings.ensure_dirs()
    assert root.stat().st_mode & 0o777 == 0o755


def test_link_and_overlap(settings, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "absent")
    for path in (
        link,
        "/",
        settings.data_dir,
        settings.plugin_dir,
        settings.artifacts_dir,
        Path(settings.plugin_dir) / "sub",
        settings.engine_db_path,
    ):
        with pytest.raises((ValueError, OSError)):
            settings.with_overrides(script_workdir=str(path)).ensure_dirs()


def test_restart_age_links(engine, monkeypatch, tmp_path):
    w = engine.db.workdirs
    sentinel = tmp_path / "outside"
    sentinel.write_text("safe")
    run = w.root / ("testrun_" + "1" * 32)
    run.mkdir()
    (run / "external").symlink_to(sentinel)
    unknown = w.root / "unknown"
    unknown.mkdir()
    link = w.root / ("run_" + "1" * 32)
    link.symlink_to(unknown)
    now = 1800000000 * 10**9
    monkeypatch.setattr("app.core.workdirs.time.time_ns", lambda: now)
    paths = []
    for i, age in enumerate([86399, 86400, 86401]):
        for name in (str(i) * 32, "node_" + str(i)):
            path = w.root / "_node_tests" / name
            path.mkdir(parents=True)
            stamp = now - age * 10**9
            os.utime(path, ns=(stamp, stamp))
            paths.append((path, age))
    for _ in range(2):
        w.sweep()
        assert not run.exists() and link.is_symlink() and unknown.exists()
        assert sentinel.read_text() == "safe"
        for path, age in paths:
            assert path.exists() == (age <= 86400)


def test_rollback_and_retry(engine, monkeypatch):
    from app.core.workdirs import after_commit

    db = engine.db
    rid = "run_" + "2" * 32
    path = db.workdirs.root / rid
    path.mkdir()
    with pytest.raises(RuntimeError):
        with db.transaction() as conn:
            after_commit(conn, rid)
            raise RuntimeError
    with db.transaction():
        pass
    assert path.exists()
    with monkeypatch.context() as m:
        m.setattr(db, "read", lambda: (_ for _ in ()).throw(OSError()))
        with db.transaction() as conn:
            after_commit(conn, rid)
        assert path.exists()
    db.workdirs.maintain()
    assert not path.exists()


def test_late_release(engine):
    from threading import Barrier, Thread

    from app.methods.base import MethodContext

    w = engine.db.workdirs
    request = "a" * 32
    scope = w.issue(("_node_tests", request))
    ctx = MethodContext("", "same", "test", node_test_request_id=request)
    path = Path(scope.directory(ctx))
    barrier = Barrier(2)
    scope.acquire()

    def late():
        try:
            barrier.wait(5)
            (path / "late").write_text("ok")
            barrier.wait(5)
        finally:
            scope.release()

    t = Thread(target=late)
    t.start()
    w.retire(scope.key)
    scope.release()
    w.maintain()
    with pytest.raises(ValueError):
        scope.acquire()
    with pytest.raises(ValueError):
        scope.directory(ctx)
    assert path.exists()
    barrier.wait(5)
    barrier.wait(5)
    t.join(5)
    assert not t.is_alive() and not path.parent.exists()


def test_same_public_id(client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.methods.builtin.core_methods import FileWriteMethod
    from tests.support import publish
    from tests.test_core_methods import _task_for_method

    gate = Barrier(2)
    paths = []
    original = FileWriteMethod.execute

    async def write(self, ctx, inputs):
        output = await original(self, ctx, inputs)
        path = Path(ctx.work_scope.directory(ctx))
        paths.append(path)
        gate.wait(5)
        assert (path / "x").read_text() == "secret"
        return output

    monkeypatch.setattr(FileWriteMethod, "execute", write)
    publish(
        client,
        _task_for_method(
            "same", "core.file_write", "1.0.0", {"path": "x", "content": "secret"}
        ),
    )

    def submit(_):
        return client.post(
            "/api/v1/tasks/same/versions/1.0.0/nodes/m1/test",
            headers={"X-Request-Id": "same"},
            json={},
        ).json()["data"]["status"]

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(submit, range(2))) == ["success", "success"]
    assert len(set(paths)) == 2 and all(not p.parent.exists() for p in paths)


def test_terminal_and_retention(engine):
    from test_review22_e_deps import _insert_run

    from app.stats import run_retention

    manager = engine.db.workdirs
    engine.settings.run_retention_days = 1
    paths = {}
    for i, status in enumerate(
        ("success", "failed", "cancelled", "interrupted", "running", "waiting")
    ):
        rid = "run_" + str(i) * 32
        _insert_run(engine, rid, "{}", status=status)
        path = manager.root / rid
        path.mkdir()
        (path / "file").write_text(status)
        paths[status] = path
    manager.sweep()
    for status, path in paths.items():
        assert path.exists() == (status in ("interrupted", "running", "waiting"))
    paths["success"].mkdir()
    with engine.db.transaction() as c:
        c.exec_driver_sql("UPDATE runs SET finished_at=1 WHERE status='success'")
    assert run_retention(engine.db, engine.settings, engine.artifact_service) == 1
    assert not paths["success"].exists()
    assert (paths["interrupted"] / "file").read_text() == "interrupted"


def test_restart_preflight():
    from scripts.review23_preflight import verify

    mount = {
        "Type": "volume",
        "Source": "/volumes/dedicated",
        "Destination": "/app/data",
    }
    previous = {
        "State": {"Running": False, "Status": "exited", "Pid": 0},
        "Id": "old",
        "Mounts": [mount],
    }
    assert verify(previous, [], "/app/data")["stopped"]
    for source in ("/volumes", "/volumes/dedicated", "/volumes/dedicated/work"):
        with pytest.raises(RuntimeError):
            verify(previous, [{"Mounts": [dict(mount, Source=source)]}], "/app/data")
    previous["State"]["Running"] = True
    with pytest.raises(RuntimeError):
        verify(previous, [], "/app/data")


def test_root_ancestor_links(settings, tmp_path):
    real = tmp_path / "private"
    real.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real)
    s = settings.with_overrides(script_workdir=str(alias / "work"))
    s.ensure_dirs()
    assert Path(s.script_workdir) == real.resolve() / "work"
    (real / "work" / "out").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        settings.with_overrides(
            script_workdir=str(alias / "work"),
            plugin_dir=str(alias / "work" / "out" / "plugins"),
        ).ensure_dirs()
    (real / "work").rename(real / "old")
    (real / "work").mkdir(mode=0o700)
    with pytest.raises(ValueError):
        s.ensure_dirs()


def test_run_cleanup_after_success(client):
    from tests.test_core_methods import _task_for_method
    from support import publish, start_run, poll_run
    import time

    publish(
        client,
        _task_for_method(
            "cleanup", "core.file_write", "1.0.0", {"path": "x", "content": "temporary"}
        ),
    )
    rid = start_run(client, "cleanup")["run"]["run_id"]
    assert poll_run(client, rid)["status"] == "success"
    path = client.app.state.engine.db.workdirs.root / rid
    for _ in range(100):
        if not path.exists():
            break
        time.sleep(0.01)
    assert not path.exists()
