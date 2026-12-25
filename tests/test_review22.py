"""Durable regression checks for review 22."""
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from support import publish, simple_log_task, poll_run
from test_schedule import _schedule_task, _create_schedule, _force_next, _schedule_row


@pytest.mark.parametrize("minutes", [999, 1000, 1001, 2001])
def test_single_catchup(api, monkeypatch, minutes):
    now = 1704067200
    monkeypatch.setattr("app.scheduler.service.time", SimpleNamespace(time=lambda: now))
    publish(api.client, _schedule_task())
    sid = _create_schedule(api.client, misfire_policy="run_once", overlap_policy="allow")["schedule_id"]
    _force_next(api.engine, sid, now - 60 * (minutes - 1))
    for _ in range(4):
        api.engine.schedule_service.tick()
    with api.engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM runs WHERE trigger_ref=:sid"), {"sid": sid}) == 1
    assert _schedule_row(api.engine, sid)["next_fire_at"] == now + 60


def test_strict_options(client):
    for path, field in [
        ("/runs/x/resume", "confirm_side_effect"),
        ("/runs/x/resume", "allow_side_effect_retry"),
        ("/tasks/x/versions/1/run?mode=draft", "allow_side_effects"),
        ("/api/v1/tasks/x/versions/1/nodes/y/test", "allow_side_effects"),
    ]:
        for value in ["false", None, 1, [], {}]:
            r = client.post(path, json={field: value})
            assert r.json()["error"]["code"] == "INVALID_REQUEST", r.text
    r = client.post("/runs/x/resume", json={"confirm_side_effect": True, "allow_side_effect_retry": False})
    assert r.json()["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize("limit,disable", [(1, False), (5, False), (5, True)])
def test_delivery_fence(api, monkeypatch, limit, disable):
    client, engine = api.client, api.engine
    service = engine.notification_service
    monkeypatch.setattr(service, "settings", SimpleNamespace(notification_max_attempts=limit,
                                                            notification_claim_seconds=30))
    url = "/api/v1/event-subscriptions"
    body = {"name": "ops", "url": "https://example.org", "event_types": ["RUN_SUCCEEDED"]}
    sid = client.post(url, json=body).json()["data"]["subscription_id"]
    publish(client, simple_log_task("notify"))
    rid = client.post("/tasks/notify/versions/1.0.0/run", json={}).json()["data"]["run"]["run_id"]
    poll_run(client, rid)
    calls = []

    def post(*args):
        calls.append(args[1])
        if disable:
            service.update_subscription(sid, {"enabled": False})
        return 503, "unavailable"

    for _ in range(7):
        with engine.db.transaction() as conn:
            conn.execute(text("UPDATE notification_deliveries SET available_at=0"))
        assert service.deliver_due(http_post=post) == 0
    item = service.list_deliveries(sid)["items"][0]
    assert item["status"] == "dead"
    assert item["attempts"] == len(calls) == (1 if disable else limit)
    assert len(set(calls)) == 1


def test_draft_pin_and_queue(engine):
    from app.run_ops import create_test_run
    from app.runtime import set_flag, QUEUE_PAUSED
    from app.core.errors import EngineError
    from tests.test_backend_recovery import _submit
    from app.engine import Engine

    engine.settings.max_concurrent_runs = engine.settings.max_concurrent_test_runs = 1
    engine.task_service.create_task(simple_log_task("draft"))
    args = (engine, "draft", "1.0.0", {}, False)
    set_flag(engine.db, QUEUE_PAUSED, True)
    with pytest.raises(EngineError, match="paused"):
        create_test_run(*args)
    set_flag(engine.db, QUEUE_PAUSED, False)
    with engine.backend.node_test_slot():
        with pytest.raises(EngineError) as error:
            create_test_run(*args)
        assert error.value.code == "CONCURRENCY_LIMIT_EXCEEDED"
    rid = create_test_run(*args)["run"]["run_id"]
    engine.task_service.delete_draft("draft", "1.0.0")
    set_flag(engine.db, QUEUE_PAUSED, True)
    production = _submit(engine, simple_log_task("prod"))
    assert engine.backend.claim_job("paused", 30) is None
    set_flag(engine.db, QUEUE_PAUSED, False)
    reopened = Engine(engine.settings)
    try:
        assert reopened.backend.claim_job("first", 30).run_id == rid
        assert reopened.backend.claim_job("second", 30).run_id == production
    finally:
        reopened.db.dispose()


def test_duplicate_upload(engine):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from app.core.errors import EngineError
    from tests.support import kit_zip

    gate = threading.Barrier(2)

    def upload(_):
        data = kit_zip()
        gate.wait(timeout=5)
        try:
            engine.plugin_manager.upload_plugin(data)
            return "installed"
        except EngineError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(upload, range(2))) == ["PLUGIN_VERSION_EXISTS", "installed"]
    with engine.db.read() as conn:
        path = conn.scalar(text("SELECT install_path FROM plugin_versions"))
        assert (Path(path) / "manifest.json").is_file()
        assert conn.scalar(text("SELECT count(*) FROM management_audit WHERE action='PLUGIN_UPLOAD'")) == 1


def _stream(engine, mode):
    import time
    from tests.test_backend_recovery import _submit
    rid = _submit(engine, simple_log_task())
    job = engine.backend.claim_job("producer", 60)
    out = {"body_mode": mode, "meta": {"options": {}}}
    with engine.db.transaction() as conn:
        engine.backend.streams.open(conn, {"run_id": rid, "trigger_ref": "route"}, out, time.time())
    job.run.update(response_meta=out["meta"], response_body_mode=mode)
    return job, out["meta"]["stream_id"]


def test_stream_timeout_and_attach_failure(engine, monkeypatch):
    import asyncio
    job, sid = _stream(engine, "sse")
    service = engine.backend.streams

    def fail(*args):
        raise RuntimeError("descriptor")

    monkeypatch.setattr(engine.backend, "get_response", fail)
    with pytest.raises(RuntimeError, match="descriptor"):
        asyncio.run(service.attach(engine, sid))
    assert not service.attached
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE stream_sessions SET last_data_at=0"))
    service.sweep()
    service.sweep()
    with engine.db.read() as conn:
        run = conn.execute(text("SELECT status,finished_at FROM runs")).one()
        assert run.status == "failed" and run.finished_at
        assert conn.scalar(text("SELECT count(*) FROM execution_events WHERE event_type='RUN_FAILED'")) == 1
        assert conn.scalar(text("SELECT retained FROM stream_budget")) == conn.scalar(
            text("SELECT sum(wire_bytes) FROM stream_events")) > 0
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE stream_sessions SET expires_at=0"))
    service.sweep()
    service.sweep()
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT retained FROM stream_budget")) == 0
        assert conn.scalar(text("SELECT payload_purged_at FROM stream_sessions"))


def test_raw_rollback(engine):
    import threading
    from sqlalchemy.exc import IntegrityError
    from app.streams import Writer
    job, sid = _stream(engine, "stream")
    service = engine.backend.streams
    writer = Writer(service, job, threading.Event(), set())
    with engine.db.transaction() as conn:
        conn.exec_driver_sql("CREATE TRIGGER fault BEFORE UPDATE ON stream_sessions "
                             "BEGIN SELECT raise(ABORT,'failure'); END")
    with pytest.raises(IntegrityError):
        writer.append(None, b"data")
    queue = service.queues[sid]
    assert not queue and not queue.ready and not queue.reserved
    with engine.db.transaction() as conn:
        conn.exec_driver_sql("DROP TRIGGER fault")
    assert writer.append(None, b"data")
    assert list(queue) == [b"data"] and queue.ready == 4


def test_script_cap_and_environment(settings, monkeypatch):
    import asyncio
    from app.methods.base import MethodContext
    from app.methods.builtin.core_methods import PythonExecMethod, ShellExecMethod
    settings.script_output_max_bytes = 8
    monkeypatch.setenv("DURACRON_PRIVATE_SENTINEL", "private")
    from app.core.workdirs import Workdirs
    settings.ensure_dirs()
    rid = "run_" + "b"*32
    ctx = MethodContext(run_id=rid, node_id="node", execution_id="exec",
                        work_scope=Workdirs(settings,None).issue((rid,)))
    result = asyncio.run(PythonExecMethod(settings).execute(ctx, {
        "code": "import os,sys\nassert 'DURACRON_PRIVATE_SENTINEL' not in os.environ\n"
                "print('12345678')\nsys.stderr.write('12345678')"}))
    assert result["result"] is None and result["stdout"] == "12345678"
    assert result["stdout_truncated"] and not result["stderr_truncated"]
    shell = asyncio.run(ShellExecMethod(settings).execute(ctx, {"command": "echo hello"}))
    assert shell["stdout"].strip() == "hello"


def test_log_limit_across_reopen(engine):
    from app.observability import NodeLogService, TRUNCATED_MARKER
    engine.settings.node_log_max_bytes = 4
    for message in ["abcd", "x", "y"]:
        NodeLogService(engine.db, engine.settings).write("e", "r", "n", "info", message)
    with engine.db.read() as conn:
        assert conn.scalars(text("SELECT message FROM node_logs ORDER BY seq")).all() == ["abcd", TRUNCATED_MARKER]


def test_unlink_retry(engine, monkeypatch):
    from pathlib import Path
    service = engine.artifact_service
    aid = service.store("test", b"test")["artifact_id"]
    path = Path(service._file_path(aid))

    def fail(_):
        raise PermissionError()

    with monkeypatch.context() as patch:
        patch.setattr(service, "remove_file", fail)
        service.delete_artifact(aid)
    assert path.exists()
    assert service.sweep() == 1
    assert not path.exists() and service.sweep() == 0


def test_legacy_missing_draft_does_not_block(engine):
    from app.run_ops import create_test_run
    from tests.test_backend_recovery import _submit
    engine.task_service.create_task(simple_log_task("old"))
    rid = create_test_run(engine, "old", "1.0.0", {}, False)["run"]["run_id"]
    with engine.db.transaction() as conn:
        conn.execute(text("DELETE FROM run_definitions"))
    engine.task_service.delete_draft("old", "1.0.0")
    next_id = _submit(engine, simple_log_task("next"))
    assert engine.backend.claim_job("worker", 10) is None
    assert engine.backend.claim_job("worker", 10).run_id == next_id
    result = engine.backend.get_run_status(rid)
    assert result["status"] == "failed" and result["error"]["code"] == "TASK_VERSION_NOT_FOUND"


def test_draft_response_and_listing(api):
    from tests.support import http_trigger_task
    engine, client = api.engine, api.client
    engine.task_service.create_task(http_trigger_task("draft_http"))
    result = client.post("/tasks/draft_http/versions/1.0.0/run?mode=draft", json={})
    assert result.status_code == 201, result.text
    rid = result.json()["data"]["run"]["run_id"]
    assert poll_run(client, rid)["status"] == "success"
    assert engine.backend.get_response(rid) is None
    assert client.get("/runs").json()["data"]["total"] == 1
    assert client.get("/api/v1/runs").json()["data"]["total"] == 0
    assert client.get("/api/v1/runs?run_kind=unknown").status_code == 400
    with engine.db.read() as conn:
        node = conn.execute(text("SELECT * FROM node_executions WHERE node_id='respond'")).one()
        assert node.status == "skipped" and "TEST_RUN_RESPONSE_SKIPPED" in node.error_json
        assert conn.scalar(text("SELECT count(*) FROM stream_sessions")) == 0


def test_terminal_replay_all_pages(api):
    client, engine = api.client, api.engine
    publish(client, simple_log_task("history"))
    rid = client.post("/tasks/history/versions/1.0.0/run", json={}).json()["data"]["run"]["run_id"]
    poll_run(client, rid)
    with engine.db.transaction() as conn:
        conn.execute(text("INSERT INTO execution_events(run_id,event_type,created_at) VALUES(:r,'TEST',0)"),
                     [{"r": rid}] * 1201)
        ids = conn.scalars(text("SELECT id FROM execution_events ORDER BY id")).all()
    response = client.get(f"/api/v1/runs/{rid}/events/stream?after_id=0")
    assert [int(line[4:]) for line in response.text.splitlines() if line.startswith("id: ")] == ids


def test_manual_replay_audit(api):
    publish(api.client, _schedule_task())
    sid = _create_schedule(api.client)["schedule_id"]
    path = f"/api/v1/schedules/{sid}/run"
    for expected in (201, 200):
        response = api.client.post(path, headers={"Idempotency-Key": "manual"}, json={})
        assert response.status_code == expected, response.text
    with api.engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM management_audit WHERE action='SCHEDULE_RUN'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM execution_events WHERE event_type='SCHEDULE_MANUAL_RUN'")) == 1


def test_delivery_insert_failure_rolls_back_terminal_state(engine):
    from sqlalchemy.exc import IntegrityError
    job, sid = _stream(engine, "sse")
    service = engine.backend.streams
    for name in ("first", "second"):
        engine.notification_service.create_subscription(
            {"name": name, "url": "https://example.org", "event_types": ["RUN_FAILED"]})
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE stream_sessions SET last_data_at=0"))
        conn.exec_driver_sql("CREATE TRIGGER fault BEFORE INSERT ON notification_deliveries "
                             "WHEN (SELECT count(*) FROM notification_deliveries)=1 "
                             "BEGIN SELECT raise(ABORT,'failure'); END")
    with pytest.raises(IntegrityError):
        service.sweep()
    with engine.db.transaction() as conn:
        assert conn.scalar(text("SELECT state FROM stream_sessions")) == "OPEN"
        assert conn.scalar(text("SELECT count(*) FROM notification_deliveries")) == 0
        assert conn.scalar(text("SELECT count(*) FROM execution_events WHERE event_type='RUN_FAILED'")) == 0
        conn.exec_driver_sql("DROP TRIGGER fault")
    service.sweep()
    service.sweep()
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM notification_deliveries")) == 2
        assert conn.scalar(text("SELECT count(*) FROM execution_events WHERE event_type='RUN_FAILED'")) == 1


def test_package_journal_replays_uncommitted_rename(engine, monkeypatch):
    from pathlib import Path
    moves = engine.plugin_manager.moves
    source = Path(engine.settings.plugin_dir) / "sample" / "1.0.0"
    source.mkdir(parents=True)
    (source / "manifest.json").write_text("{}")
    destination = moves.root / ".cold" / "sample" / "1.0.0"
    with monkeypatch.context() as patch:
        patch.setattr(moves, "reconcile", lambda _: None)
        with pytest.raises(RuntimeError, match="loss"):
            with moves.writer(source, destination):
                source.rename(destination)
                raise RuntimeError("loss")
    moves.reconcile()
    moves.reconcile()
    assert (source / "manifest.json").read_text() == "{}" and not destination.exists()


def test_periodic_recovery_no_healthy_writers(engine):
    from sqlalchemy import event
    from tests.test_backend_recovery import _submit
    rid = _submit(engine, simple_log_task())
    statements = []
    event.listen(engine.db.engine, "before_cursor_execute", lambda c, cur, sql, *args: statements.append(sql))
    engine.recovery.run_once(periodic=True)
    assert not [sql for sql in statements if sql.startswith("BEGIN IMMEDIATE")]
    with engine.db.transaction() as conn:
        conn.execute(text("DELETE FROM execution_jobs"))
    engine.recovery.run_once(periodic=True)
    assert engine.backend.get_run_status(rid)["status"] == "interrupted"


@pytest.mark.parametrize("field,value", [("ttl_seconds", "0"), ("run_id", "missing"), ("name", "n" * 256)])
def test_multipart_metadata(client, field, value):
    response = client.post("/api/v1/artifacts", files={"file": ("f", b"x")}, data={field: value})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "ARTIFACT_INVALID"


def test_reader_snapshot_and_writer_progress(engine):
    from concurrent.futures import ThreadPoolExecutor
    from app.runtime import QUEUE_PAUSED, set_flag
    with ThreadPoolExecutor(1) as pool:
        with engine.db.read() as reader:
            query = text("SELECT count(*) FROM runtime_flags")
            before = reader.scalar(query)
            pool.submit(set_flag, engine.db, QUEUE_PAUSED, True).result(timeout=2)
            assert reader.scalar(query) == before
    with engine.db.read() as conn:
        assert conn.scalar(query) == before + 1


def test_business_budget_exact(engine):
    from app.core.utils import compact_json_bytes
    from app.methods.base import MethodBusinessError
    sql = "SELECT 'cafe' AS value UNION ALL SELECT 'quote\"'"
    expected = engine.business.query(sql)
    size = compact_json_bytes(expected)
    assert engine.business.query_bounded(sql, None, size) == expected
    with pytest.raises(MethodBusinessError) as error:
        engine.business.query_bounded(sql, None, size - 1)
    assert error.value.code == "NODE_OUTPUT_TOO_LARGE"
    assert engine.business.query("SELECT 1")["row_count"] == 1


def test_draft_race_one_slot(engine, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from app.run_ops import create_test_run
    from app.core.errors import EngineError
    engine.settings.max_concurrent_test_runs = 1
    engine.task_service.create_task(simple_log_task("race"))
    submit = engine.backend.submit_run
    gate = threading.Barrier(2)

    def synchronized(submission):
        gate.wait(timeout=5)
        return submit(submission)

    def run(_):
        try:
            create_test_run(engine, "race", "1.0.0", {}, False)
            return "accepted"
        except EngineError as exc:
            return exc.code

    monkeypatch.setattr(engine.backend, "submit_run", synchronized)
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(run, range(2))) == ["CONCURRENCY_LIMIT_EXCEEDED", "accepted"]
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM runs")) == 1
        assert conn.scalar(text("SELECT count(*) FROM run_definitions")) == 1


def test_upgrade_active_run_and_stream(engine, monkeypatch):
    from alembic import command
    from tests.test_alembic import _alembic_config
    from app.engine import Engine
    from tests.test_backend_recovery import _submit
    from app.runtime import set_flag, QUEUE_PAUSED
    url = engine.settings.database_url
    monkeypatch.setenv("ENGINE_DATABASE_URL", url)
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    rid = _submit(engine, simple_log_task("active"))
    set_flag(engine.db, QUEUE_PAUSED, True)
    command.downgrade(cfg, "0005_business_plans")
    with engine.db.transaction() as conn:
        conn.exec_driver_sql("INSERT INTO stream_sessions(stream_id,run_id,route_id,mode,state,options_json,"
                             "owner_epoch,opened_at,last_data_at) VALUES('s','old','r','sse','COMPLETED','{}','x',0,0)")
        conn.exec_driver_sql("INSERT INTO stream_events(stream_id,seq,event_name,data_json,wire_bytes,created_at)"
                             " VALUES('s',1,'done','{}',31,0)")
    for _ in range(2):
        command.upgrade(cfg, "head")
        reopened = Engine(engine.settings)
        try:
            assert reopened.backend.claim_job("paused", 10) is None
            with reopened.db.read() as conn:
                assert conn.scalar(text("SELECT retained FROM stream_budget")) == 31
                assert conn.scalar(text("SELECT run_id FROM execution_jobs")) == rid
                assert conn.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
                assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
        finally:
            reopened.db.dispose()


def test_bundle_single_pass_and_prune(engine, monkeypatch):
    import io
    import json
    import zipfile
    from tests.test_bundles import _bundle_zip
    from tests.support import zip_bytes
    with zipfile.ZipFile(io.BytesIO(_bundle_zip())) as package:
        files = {name.split("/", 1)[1]: package.read(name) for name in package.namelist() if not name.endswith("/")}
    manifest = json.loads(files["manifest.json"])
    original = json.loads(files.pop("resources/tasks/hello.json"))
    paths = [f"resources/tasks/task{i}.json" for i in range(12)]
    manifest["resources"]["tasks"] = paths
    for i, path in enumerate(paths):
        files[path] = json.dumps({**original, "task_id": f"bundlepkg.task{i}"})
    files["manifest.json"] = json.dumps(manifest)
    engine.plugin_manager.upload_plugin(zip_bytes(files))
    service = engine.bundle_service
    read = service._read_install_file
    calls = []

    def count(path, rel):
        calls.append(rel)
        return read(path, rel)

    monkeypatch.setattr(service, "_read_install_file", count)
    assert service.apply("bundlepkg", "1.0.0")["summary"]["create"] == len(paths)
    assert sorted(calls) == sorted(paths)
    manifest["version"] = "2.0.0"
    manifest["methods"][0]["version"] = "2.0.0"
    manifest["resources"]["tasks"] = paths[:1]
    files["manifest.json"] = json.dumps(manifest)
    engine.plugin_manager.upload_plugin(zip_bytes(files))
    result = service.apply("bundlepkg", "2.0.0", prune=True)
    assert sum(item["action"] == "remove" for item in result["items"]) == 11
    with engine.db.read() as conn:
        assert conn.execute(text("SELECT revision,bundle_plugin_version FROM task_versions")).one() == (1, "2.0.0")


def test_failed_backfill_resumes_and_upgrade_guards(tmp_path, monkeypatch):
    import asyncio

    from alembic import command
    from sqlalchemy import create_engine, text
    from tests.conftest import build_settings
    from tests.test_alembic import _alembic_config
    from app.engine import Engine

    root = tmp_path / "upgrade_fixture"
    root.mkdir()
    settings = build_settings(str(root))
    settings.ensure_dirs()
    url = settings.database_url
    monkeypatch.setenv("ENGINE_DATABASE_URL", url)
    cfg = _alembic_config()
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    raw = create_engine(url)
    try:
        with raw.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO package_moves(operation_id,source,destination,identity,hashes_json,"
                "manifest_digest) VALUES('op','a','b','id','{}','')")
        with pytest.raises(RuntimeError, match="Reconcile package moves"):
            command.downgrade(cfg, "0007_accounting")
        with raw.begin() as conn:
            conn.exec_driver_sql("DELETE FROM package_moves")
            conn.exec_driver_sql(
                "INSERT INTO artifact_unlinks(artifact_id,created_at) VALUES('a1',1)")
        with pytest.raises(RuntimeError, match="Drain pending artifact unlinks"):
            command.downgrade(cfg, "0006_run_definitions")
        with raw.begin() as conn:
            conn.exec_driver_sql("DELETE FROM artifact_unlinks")
        command.downgrade(cfg, "0006_run_definitions")

        with raw.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,"
                "subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,"
                "created_at,updated_at,version,run_kind)"
                " VALUES('live','t','1','h','api','running',0,'{}',0,0,10,10,1,'production')")
            conn.exec_driver_sql(
                "INSERT INTO runs(run_id,task_id,task_version,definition_hash,trigger_source,status,"
                "subflow_depth,dependency_snapshot_json,response_committed,cancel_requested,"
                "created_at,updated_at,finished_at,version,run_kind)"
                " VALUES('stale','t','1','h','api','interrupted',0,'{\"methods\":[]}',0,0,10,10,11,1,"
                "'production')")
            conn.exec_driver_sql(
                "INSERT INTO execution_events(run_id,event_type,event_data_json,created_at)"
                " VALUES('live','RUN_STARTED','{}',10)")
            conn.exec_driver_sql(
                "INSERT INTO notification_deliveries(delivery_id,subscription_id,event_id,payload_json,"
                "status,attempts,available_at,created_at)"
                " VALUES('del-pending','sub',(SELECT id FROM execution_events LIMIT 1),'{}','pending',"
                "0,10,10)")
            conn.exec_driver_sql(
                "INSERT INTO idempotency_keys(id,scope,key,request_hash,run_id,response_body_mode,"
                "created_at) VALUES('replay','task','k','h','stale','json',10)")
            conn.exec_driver_sql(
                "INSERT INTO stream_sessions(stream_id,run_id,route_id,mode,state,options_json,"
                "owner_epoch,opened_at,last_data_at) VALUES('st','live','r','raw','open','{}','e',10,10)")
            conn.exec_driver_sql(
                "INSERT INTO stream_events(stream_id,seq,event_name,data_json,wire_bytes,created_at)"
                " VALUES('st',1,'a','\"x\"',11,10)")
            conn.exec_driver_sql(
                "INSERT INTO stream_events(stream_id,seq,event_name,data_json,wire_bytes,created_at)"
                " VALUES('st',2,'b','\"yy\"',20,10)")

        # A backfill failure must leave the revision at 0006 so a later upgrade can resume.
        with raw.begin() as conn:
            conn.exec_driver_sql("DROP TABLE IF EXISTS stream_budget")
            conn.exec_driver_sql("CREATE TABLE stream_budget(id INTEGER PRIMARY KEY,"
                                 " retained INTEGER NOT NULL)")
            conn.exec_driver_sql(
                "CREATE TRIGGER block_backfill BEFORE INSERT ON stream_budget"
                " BEGIN SELECT RAISE(ABORT,'injected backfill failure'); END")
        with pytest.raises(Exception):
            command.upgrade(cfg, "head")
        with raw.connect() as conn:
            assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == (
                "0006_run_definitions")
        with raw.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER block_backfill")
        command.upgrade(cfg, "head")
        with raw.connect() as conn:
            assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == (
                "0008_package_moves")
            assert conn.exec_driver_sql("SELECT retained FROM stream_budget").scalar() == 31
            assert conn.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
            assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
            assert conn.exec_driver_sql(
                "SELECT status FROM runs WHERE run_id='live'").scalar() == "running"
            assert conn.exec_driver_sql(
                "SELECT status FROM runs WHERE run_id='stale'").scalar() == "interrupted"
            assert conn.exec_driver_sql(
                "SELECT dependency_snapshot_json FROM runs WHERE run_id='stale'").scalar() == (
                '{"methods":[]}')
            assert conn.exec_driver_sql(
                "SELECT count(*) FROM notification_deliveries WHERE delivery_id='del-pending'"
                " AND status='pending'").scalar() == 1
            assert conn.exec_driver_sql(
                "SELECT run_id FROM idempotency_keys WHERE id='replay'").scalar() == "stale"
            triggers = {row[0] for row in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger'").all()}
            assert {"stream_bytes_INSERT", "stream_bytes_DELETE"} <= triggers
    finally:
        raw.dispose()

    async def cycle():
        eng = Engine(settings)
        try:
            await eng.startup()
            ok, checks = eng.readiness()
            assert ok, checks
            with eng.db.read() as conn:
                assert conn.scalar(text(
                    "SELECT count(*) FROM notification_deliveries WHERE status='pending'")) == 1
                assert conn.scalar(text("SELECT retained FROM stream_budget")) == 31
        finally:
            await eng.shutdown()
            eng.db.dispose()

    for _ in range(2):
        asyncio.run(cycle())


def test_lease_lost_warning_formats_arguments():
    import logging
    from app.execution.builtin import worker as worker_module
    from app.execution.builtin.worker import WorkerPool
    from app.execution.interface import ClaimedJob, CommitOutcome

    job = ClaimedJob(
        job_id="job-warn", run_id="run-warn", node_id="log1", node_type="method",
        execution_id="exec-warn", attempts=1, max_attempts=3, lease_version=1,
        requeued_reason=None, input={}, node_config={}, run={}, definition=None,
        dependency_snapshot={},
    )
    outcome = CommitOutcome(
        status="lease_lost", run_id="run-warn", job_id="job-warn",
        execution_id="exec-warn", detail="lease expired",
    )
    captured = []

    class CaptureLogger:
        def warning(self, message, *args):
            captured.append(logging.LogRecord(
                "duracron.worker", logging.WARNING, __file__, 1, message, args, None))

    original = worker_module.logger
    worker_module.logger = CaptureLogger()
    try:
        WorkerPool._log_outcome(None, "worker-warn", job, outcome)
    finally:
        worker_module.logger = original
    assert captured
    message = captured[-1].getMessage()
    assert "job-warn" in message and "worker-warn" in message and "lease expired" in message


def test_secret_refs_commit_is_atomic(engine):
    from sqlalchemy.exc import DatabaseError
    from tests.test_backend_recovery import _submit

    rid = _submit(engine, simple_log_task("refs_atomic"))
    job = engine.backend.claim_job("worker", 30)
    job.secret_refs = (("token", 1),)
    with engine.db.transaction() as conn:
        conn.exec_driver_sql(
            "CREATE TRIGGER fault_refs BEFORE UPDATE OF secret_refs_json ON node_executions"
            " BEGIN SELECT RAISE(ABORT,'refs failure'); END")
    with pytest.raises(DatabaseError):
        engine.backend.commit_leaf_success(job, "worker", job.lease_version, {"ok": True})
    with engine.db.read() as conn:
        row = conn.execute(text(
            "SELECT status, secret_refs_json FROM node_executions WHERE node_id='log1'")).one()
        assert row.status == "running" and row.secret_refs_json is None
        assert conn.scalar(text(
            "SELECT count(*) FROM execution_events WHERE run_id=:r AND event_type='RUN_SUCCEEDED'"),
            {"r": rid}) == 0
    with engine.db.transaction() as conn:
        conn.exec_driver_sql("DROP TRIGGER fault_refs")
    outcome = engine.backend.commit_leaf_success(job, "worker", job.lease_version, {"ok": True})
    assert outcome.status == "committed", outcome
    import json as jsonlib
    with engine.db.read() as conn:
        raw = conn.scalar(text(
            "SELECT secret_refs_json FROM node_executions WHERE node_id='log1'"))
    assert jsonlib.loads(raw) == [{"name": "token", "revision": 1}]


def test_webhook_headers_join_in_wire_order_and_reject_duplicates(client):
    from sqlalchemy import text
    from app.streams import digest
    from tests.test_webhooks_response import _webhook_task, create_route
    from support import publish

    task = _webhook_task("wh_repeat_headers", body={
        "success": True, "data": {"echo": {"$ref": "input"}}, "error": None,
    })
    publish(client, task)
    route = create_route(client, "hooks/repeat", "wh_repeat_headers")
    response = client.post(
        "/webhooks/hooks/repeat",
        json={"k": 1},
        headers=[("X-Custom-Header", "H1"), ("X-Custom-Header", "H2"), ("X-Single", "one")],
    )
    assert response.status_code == 201, response.text
    assert response.json()["data"]["echo"]["headers"]["x-custom-header"] == "H1, H2"
    assert response.json()["data"]["echo"]["headers"]["x-single"] == "one"

    engine = client.app.state.engine
    with engine.db.transaction() as conn:
        conn.execute(text(
            "INSERT INTO stream_sessions(stream_id,run_id,route_id,mode,state,options_json,"
            "owner_epoch,resume_token_hash,opened_at,last_data_at,last_seq,expires_at)"
            " VALUES('s1','r1',:route,'sse','COMPLETED','{}','e',:h,1,1,2,9999999999)"),
            {"route": route["route_id"], "h": digest("resume-token")})
    duplicate_resume = client.get(
        "/webhook-streams/s1",
        headers=[("x-duracron-resume-token", "a"), ("x-duracron-resume-token", "b")])
    assert duplicate_resume.status_code == 400
    duplicate_cursor = client.get(
        "/webhook-streams/s1",
        headers=[("x-duracron-resume-token", "resume-token"),
                 ("last-event-id", "0"), ("last-event-id", "1")])
    assert duplicate_cursor.status_code == 400


def test_subflow_wait_projection_detail_list_signal_and_restart(engine):
    import time
    from app.core.errors import EngineError
    from app.core.utils import json_dumps
    from app.engine import Engine
    from tests.test_backend_recovery import _submit

    rid = _submit(engine, simple_log_task("wait_scope"))
    now = time.time()
    state = {
        "format": 1, "run_id": rid, "tokens": {},
        "scopes": {
            "root": {"type": "root", "scope_id": "root", "node_outputs": {},
                     "node_errors": {}, "node_status": {}, "pending": []},
            "sf": {"type": "subflow", "scope_id": "sf", "node_id": "sub",
                   "child_run_id": "child", "failure_policy": "fail_parent",
                   "parent_path": ["root"], "parent_token_id": "t1",
                   "execution_id": "e1", "input": {}, "status": "waiting",
                   "output": None, "error": None, "seq": 1},
        },
        "token_seq": 1, "scope_seq": 2, "executions": {}, "total_executions": 0,
        "terminal": None,
    }
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE runs SET status='waiting' WHERE run_id=:r"), {"r": rid})
        conn.execute(text(
            "INSERT INTO execution_checkpoints(run_id, checkpoint_version, execution_state_json,"
            " created_at) VALUES(:r, 999, :s, :now)"), {"r": rid, "s": json_dumps(state), "now": now})
    detail = engine.run_service.get_run(rid)
    assert detail["waiting_for"] == [
        {"kind": "subflow", "node_id": "sub", "signal_name": None, "deadline_at": None}]
    assert detail["waiting_reason"] == "subflow"
    listed = engine.run_service.list_runs(filters={"task_id": "wait_scope"})["items"][0]
    assert listed["waiting_for"] == detail["waiting_for"]
    assert listed["waiting_reason"] == "subflow"
    with pytest.raises(EngineError) as error:
        engine.backend.deliver_signal(rid, "go", "sig-1", {}, "hash")
    assert error.value.code == "SIGNAL_NOT_EXPECTED"
    assert error.value.details["waiting_for"] == detail["waiting_for"]

    reopened = Engine(engine.settings)
    try:
        after = reopened.run_service.get_run(rid)
        assert after["waiting_for"] == detail["waiting_for"]
        assert after["waiting_reason"] == "subflow"
    finally:
        reopened.db.dispose()

    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE runs SET status='success' WHERE run_id=:r"), {"r": rid})
    assert engine.run_service.get_run(rid)["waiting_for"] == []
    assert engine.run_service.get_run(rid)["waiting_reason"] is None


def test_get_response_projects_without_parsing_run_payloads(engine):
    from tests.test_backend_recovery import _submit

    rid = _submit(engine, simple_log_task("response_projection"))
    assert engine.backend.get_response(rid) is None
    with engine.db.transaction() as conn:
        conn.execute(text(
            "UPDATE runs SET input_json='not-json', output_json='not-json',"
            " error_json='not-json', response_committed=1, response_source='response_node',"
            " response_status_code=200, response_headers_json=:headers,"
            " response_body_json=:body, response_body_mode='json',"
            " response_meta_json=:meta, response_committed_at=1 WHERE run_id=:r"),
            {"r": rid, "headers": '{"x": "y"}', "body": '{"ok": true}', "meta": "{}"})
    response = engine.backend.get_response(rid)
    assert response["committed"] is True and response["body"] == {"ok": True}
    assert response["headers"] == {"x": "y"} and response["status_code"] == 200


def test_node_log_batch_uses_one_transaction(engine):
    from sqlalchemy import event
    from app.observability import NodeLogService

    service = NodeLogService(engine.db, engine.settings)
    statements = []

    def spy(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine.db.engine, "before_cursor_execute", spy)
    try:
        service.write_batch(
            "exec-batch", "run-batch", "node-batch",
            [("info", f"message-{i}", float(i)) for i in range(100)])
    finally:
        event.remove(engine.db.engine, "before_cursor_execute", spy)
    begins = [sql for sql in statements if sql.lstrip().upper().startswith("BEGIN")]
    assert len(begins) == 1
    with engine.db.read() as conn:
        assert conn.scalar(text(
            "SELECT count(*) FROM node_logs WHERE execution_id='exec-batch'")) == 100
        assert conn.scalars(text(
            "SELECT message FROM node_logs WHERE execution_id='exec-batch' ORDER BY seq LIMIT 3")).all() == [
            "message-0", "message-1", "message-2"]


@pytest.mark.parametrize("total", [499, 500, 501, 1000])
def test_event_stream_drains_pages_and_reconnects(api, total):
    from support import publish, poll_run

    client, engine = api.client, api.engine
    publish(client, simple_log_task(f"events_{total}"))
    rid = client.post(f"/tasks/events_{total}/versions/1.0.0/run", json={}).json()["data"]["run"]["run_id"]
    poll_run(client, rid)
    with engine.db.transaction() as conn:
        conn.execute(text(
            "INSERT INTO execution_events(run_id,event_type,created_at) VALUES(:r,'TEST',0)"),
            [{"r": rid}] * total)
        ids = conn.scalars(text(
            "SELECT id FROM execution_events WHERE run_id=:r ORDER BY id"), {"r": rid}).all()
    response = client.get(f"/api/v1/runs/{rid}/events/stream?after_id=0")
    seen = [int(line[4:]) for line in response.text.splitlines() if line.startswith("id: ")]
    assert seen == ids
    mid = ids[len(ids) // 2]
    resumed = client.get(f"/api/v1/runs/{rid}/events/stream?after_id={mid}")
    tail = [int(line[4:]) for line in resumed.text.splitlines() if line.startswith("id: ")]
    assert tail == ids[len(ids) // 2 + 1:]


def test_catchup_handles_dst_fold_gap_and_exact_boundary():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.scheduler.service import ScheduleService

    def ts(tz, year, month, day, hour, minute):
        return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(tz)).timestamp()

    for tz, start, now in [
        ("America/New_York", ts("America/New_York", 2024, 11, 3, 0, 59),
         ts("America/New_York", 2024, 11, 3, 3, 59)),
        ("America/New_York", ts("America/New_York", 2024, 3, 10, 1, 30),
         ts("America/New_York", 2024, 3, 10, 3, 30)),
    ]:
        due, following = ScheduleService._due_and_next(None, "* * * * *", tz, start, now)
        assert due[0] == start and len(set(due)) == len(due)
        assert due[-1] <= now < following
        assert round(following - due[-1]) == 60
    exact = 1704067200
    due, following = ScheduleService._due_and_next(None, "* * * * *", "UTC", exact, exact + 60)
    assert due == [exact, exact + 60] and following == exact + 120
