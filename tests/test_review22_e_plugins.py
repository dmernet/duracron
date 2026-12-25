"""22E.1 plugin package publication ownership and crash recovery (R7/G03)."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import threading
import time

import pytest
from sqlalchemy import text

from app.core.utils import now_ts
from support import kit_files, kit_zip, upload_plugin, zip_bytes


def _zip(marker: str, *, plugin_id: str = "testkit", version: str = "1.0.0") -> bytes:
    files = kit_files(plugin_id=plugin_id, version=version, top="pkg")
    files["requirements.txt"] = f"# marker {marker}\n"
    return zip_bytes(files, top="pkg")


def _insert_run(engine, run_id, snapshot):
    with engine.db.transaction() as conn:
        conn.execute(
            text(
                "INSERT INTO runs (run_id, task_id, task_version, definition_hash, trigger_source,"
                " status, subflow_depth, dependency_snapshot_json, response_committed,"
                " cancel_requested, created_at, updated_at, version, run_kind)"
                " VALUES (:rid, 'pin_task', '1.0.0', 'hash', 'api', 'interrupted', 0, :snap,"
                " 0, 0, :now, :now, 1, 'production')"
            ),
            {"rid": run_id, "snap": json.dumps(snapshot, separators=(",", ":")), "now": now_ts()},
        )


def _plugin_counts(engine):
    with engine.db.read() as conn:
        return {
            "versions": conn.scalar(text("SELECT count(*) FROM plugin_versions")),
            "moves": conn.scalar(text("SELECT count(*) FROM package_moves")),
            "audits": conn.scalar(
                text("SELECT count(*) FROM management_audit WHERE action='PLUGIN_UPLOAD'")
            ),
        }


def test_duplicate_upload_race_keeps_winner_and_one_audit(client, monkeypatch):
    engine = client.app.state.engine
    manager = engine.plugin_manager
    entered = threading.Event()
    release = threading.Event()
    original = manager.moves.writer

    @contextmanager
    def gated_writer(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=5)
        with original(*args, **kwargs) as conn:
            yield conn

    monkeypatch.setattr(manager.moves, "writer", gated_writer)
    results = {}

    def worker(actor: str, marker: str):
        try:
            results[actor] = ("ok", manager.upload_plugin(_zip(marker), actor=actor,
                                                          request_id=f"req-{actor}"))
        except Exception as exc:  # noqa: BLE001
            results[actor] = ("err", getattr(exc, "code", type(exc).__name__))

    first = threading.Thread(target=worker, args=("alice", "alice"))
    first.start()
    assert entered.wait(timeout=5)
    second = threading.Thread(target=worker, args=("bob", "bob"))
    second.start()
    time.sleep(0.2)
    release.set()
    first.join(timeout=5)
    second.join(timeout=5)
    assert not first.is_alive() and not second.is_alive()

    assert sorted(state for state, _ in results.values()) == ["err", "ok"]
    conflict = [value for state, value in results.values() if state == "err"]
    assert conflict == ["PLUGIN_VERSION_EXISTS"]
    winner = next(actor for actor, (state, _) in results.items() if state == "ok")

    install = Path(manager.resolve_install_path("testkit", "1.0.0"))
    assert (install / "requirements.txt").read_text() == f"# marker {winner}\n"
    with engine.db.read() as conn:
        audits = conn.execute(text(
            "SELECT actor, resource_id, resource_version FROM management_audit"
            " WHERE action='PLUGIN_UPLOAD'"
        )).mappings().all()
    assert len(audits) == 1
    assert (audits[0]["actor"], audits[0]["resource_id"], audits[0]["resource_version"]) == (
        winner, "testkit", "1.0.0")
    assert _plugin_counts(engine)["moves"] == 0


def test_injected_rename_uniqueness_and_audit_failures_roll_back(client, monkeypatch):
    engine = client.app.state.engine
    manager = engine.plugin_manager
    root = Path(engine.settings.plugin_dir).resolve()

    def _assert_clean():
        counts = _plugin_counts(engine)
        assert counts["versions"] == 0 and counts["moves"] == 0 and counts["audits"] == 0
        assert not (root / "testkit" / "1.0.0").exists()
        tmp = root / ".tmp"
        assert not tmp.exists() or not any(tmp.iterdir())

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", lambda self, target: (_ for _ in ()).throw(OSError("rename fail")))
        with pytest.raises(OSError):
            manager.upload_plugin(_zip("rename-fail"), actor="rename")
        _assert_clean()

    with monkeypatch.context() as patch:
        patch.setattr(manager, "_check_exports_tx", lambda *a, **k: None)
        now = now_ts()
        with engine.db.transaction() as conn:
            conn.execute(text(
                "INSERT INTO plugins (plugin_id, name, description, created_at, updated_at)"
                " VALUES ('testkit', 'pre', '', :now, :now)"), {"now": now})
            conn.execute(text(
                "INSERT INTO plugin_versions (id, plugin_id, version, status, manifest_json,"
                " install_path, cold_path, last_error, created_at, updated_at)"
                " VALUES ('plgv_pre', 'testkit', '1.0.0', 'uploaded', '{}', '/tmp/none', NULL,"
                " NULL, :now, :now)"), {"now": now})
        before = _plugin_counts(engine)
        with pytest.raises(Exception):
            manager.upload_plugin(_zip("uniqueness-fail"), actor="unique")
        after = _plugin_counts(engine)
        assert after["versions"] == before["versions"]
        assert after["moves"] == 0 and after["audits"] == before["audits"]
        assert not (root / "testkit" / "1.0.0").exists()
        assert not any((root / ".tmp").iterdir())
        with engine.db.transaction() as conn:
            conn.execute(text("DELETE FROM plugin_versions WHERE id='plgv_pre'"))
            conn.execute(text("DELETE FROM plugins WHERE plugin_id='testkit'"))

    with monkeypatch.context() as patch:
        patch.setattr(
            "app.plugins.manager.record_audit",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("audit fail")),
        )
        with pytest.raises(RuntimeError):
            manager.upload_plugin(_zip("audit-fail"), actor="audit")
        _assert_clean()


def test_reconcile_unfinished_moves_and_preserve_unmatched_material(client):
    engine = client.app.state.engine
    manager = engine.plugin_manager
    root = Path(engine.settings.plugin_dir).resolve()
    moves = manager.moves

    def _dir(path: Path, content: str):
        path.mkdir(parents=True, exist_ok=True)
        (path / "file.txt").write_text(content)

    def _hashes(path: Path):
        return {"file.txt": hashlib.sha256((path / "file.txt").read_bytes()).hexdigest()}

    def _identity(path: Path):
        stat = path.stat()
        return f"{stat.st_dev}:{stat.st_ino}"

    # Uncommitted publication: destination exists, metadata rolled back.
    uncommitted = root / "testkit" / "1.0.0"
    _dir(uncommitted, "rolled back")
    with engine.db.transaction() as conn:
        conn.execute(text(
            "INSERT INTO package_moves (operation_id, source, destination, identity,"
            " hashes_json, manifest_digest, committed)"
            " VALUES ('op-uncommitted', '.tmp/op-uncommitted', 'testkit/1.0.0', :ident, :hashes,"
            " '', 0)"),
            {"ident": _identity(uncommitted), "hashes": json.dumps(_hashes(uncommitted))},
        )
    # Committed deletion left physical quarantine behind.
    trash = root / ".trash" / "op-committed"
    _dir(trash, "deleted package")
    with engine.db.transaction() as conn:
        conn.execute(text(
            "INSERT INTO package_moves (operation_id, source, destination, identity,"
            " hashes_json, manifest_digest, committed)"
            " VALUES ('op-committed', 'testkit/1.0.0', '.trash/op-committed', :ident, :hashes,"
            " '', 1)"),
            {"ident": _identity(trash), "hashes": json.dumps(_hashes(trash))},
        )

    moves.reconcile()
    assert not uncommitted.exists()
    assert not trash.exists()
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM package_moves")) == 0

    # Unknown files are never adopted or removed by reconciliation.
    unknown = root / "ghost" / "1.0.0"
    _dir(unknown, "keep me")
    moves.reconcile()
    assert (unknown / "file.txt").read_text() == "keep me"
    result = upload_plugin(client, _zip("ghost", plugin_id="ghost"))
    assert result.status_code == 409
    assert result.json()["error"]["code"] == "PLUGIN_VERSION_EXISTS"
    assert (unknown / "file.txt").read_text() == "keep me"


def test_active_pin_racing_uninstall_is_rechecked_under_writer(client, monkeypatch):
    engine = client.app.state.engine
    manager = engine.plugin_manager
    assert upload_plugin(client, _zip("race")).status_code == 201
    assert client.post("/plugins/testkit/versions/1.0.0/enable").status_code == 200
    original = manager.moves.writer

    @contextmanager
    def pin_before_writer(*args, **kwargs):
        _insert_run(
            engine,
            "run_race_pin",
            {"methods": [{"method_id": "testkit.echo", "method_version": "1.0.0",
                          "provider_type": "plugin", "provider_id": "testkit",
                          "provider_version": "1.0.0"}]},
        )
        with original(*args, **kwargs) as conn:
            yield conn

    monkeypatch.setattr(manager.moves, "writer", pin_before_writer)
    response = client.post("/plugins/testkit/versions/1.0.0/uninstall")
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "PLUGIN_DEPENDENCY_ACTIVE_RUN"
    assert (Path(engine.settings.plugin_dir).resolve() / "testkit" / "1.0.0").is_dir()
    data = client.get("/plugins/testkit/versions/1.0.0").json()["data"]
    assert data["status"] == "enabled"


def test_committed_publication_survives_two_restarts(settings_factory):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory()
    engine1 = Engine(settings)
    with TestClient(create_app(settings=settings, engine=engine1)) as c1:
        assert upload_plugin(c1, _zip("cold-winner")).status_code == 201
        manager = engine1.plugin_manager
        install = Path(manager.resolve_install_path("testkit", "1.0.0"))
        files = {
            str(path.relative_to(install)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in install.rglob("*") if path.is_file()
        }
        stat = install.stat()
        with engine1.db.transaction() as conn:
            conn.execute(text(
                "INSERT INTO package_moves (operation_id, source, destination, identity,"
                " hashes_json, manifest_digest, committed)"
                " VALUES ('op-dup', '.tmp/op-dup', 'testkit/1.0.0', :ident, :hashes, '', 1)"),
                {"ident": f"{stat.st_dev}:{stat.st_ino}", "hashes": json.dumps(files)},
            )
        # A committed deletion left quarantine material behind.
        trash = Path(settings.plugin_dir).resolve() / ".trash" / "op-deleted"
        trash.mkdir(parents=True, exist_ok=True)
        (trash / "marker").write_text("x")
        tstat = trash.stat()
        with engine1.db.transaction() as conn:
            conn.execute(text(
                "INSERT INTO package_moves (operation_id, source, destination, identity,"
                " hashes_json, manifest_digest, committed)"
                " VALUES ('op-delete', 'other/1.0.0', '.trash/op-deleted', :ident, :hashes, '', 1)"),
                {"ident": f"{tstat.st_dev}:{tstat.st_ino}",
                 "hashes": json.dumps({"marker": hashlib.sha256(b"x").hexdigest()})},
            )

    for attempt in range(2):
        engine = Engine(settings)
        with TestClient(create_app(settings=settings, engine=engine)) as client:
            assert (Path(settings.plugin_dir).resolve() / "testkit" / "1.0.0").is_dir()
            assert not (Path(settings.plugin_dir).resolve() / ".trash" / "op-deleted").exists()
            with engine.db.read() as conn:
                assert conn.scalar(text("SELECT count(*) FROM package_moves")) == 0
            if attempt == 0:
                enabled = client.post("/plugins/testkit/versions/1.0.0/enable")
                assert enabled.status_code == 200, enabled.text
            data = client.get("/plugins/testkit/versions/1.0.0").json()["data"]
            assert data["status"] == "enabled", data
            assert client.get("/methods/testkit.echo/versions/1.0.0").status_code == 200
            assert (Path(data["install_path"]) / "requirements.txt").read_text() == "# marker cold-winner\n"
