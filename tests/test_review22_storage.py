"""Storage, retention and recovery checks for review 22 (R11-R14, F.3)."""
from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import event, text

from app.core.utils import now_ts
from app.stats import run_retention
from tests.support import simple_log_task


def _file_backend(tmp_path):
    from app.storage.sqlite.database import SQLiteDatabaseBackend

    url = "sqlite:///" + str(tmp_path / "review22.db").replace("\\", "/")
    return SQLiteDatabaseBackend(url)


def _insert_run(conn, run_id, **values):
    params = dict(
        run_id=run_id, task_id="retention", task_version="1.0.0", definition_hash="hash",
        trigger_source="api", status="success", subflow_depth=0, dependency_snapshot_json="{}",
        response_committed=0, cancel_requested=0, created_at=now_ts() - 300000,
        updated_at=now_ts() - 300000, version=1, run_kind="production",
    )
    params.update(values)
    columns = ",".join(params)
    placeholders = ",".join(":" + name for name in params)
    conn.execute(text(f"INSERT INTO runs ({columns}) VALUES ({placeholders})"), params)


def test_file_backed_concurrency_timings_and_rollback(tmp_path):
    db = _file_backend(tmp_path)
    try:
        db.create_all()
        with db.transaction() as conn:
            conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS probe(x INTEGER)")

        held = threading.Event()
        release = threading.Event()

        def reader():
            with db.read() as conn:
                conn.exec_driver_sql("SELECT 1").fetchall()
                held.set()
                release.wait(timeout=5)

        thread = threading.Thread(target=reader)
        thread.start()
        assert held.wait(timeout=5)
        started = time.monotonic()
        with db.read() as conn:
            assert conn.exec_driver_sql("SELECT 1").scalar() == 1
        assert time.monotonic() - started < 0.5
        with db.transaction() as conn:
            conn.exec_driver_sql("INSERT INTO probe(x) VALUES (1)")
        release.set()
        thread.join(timeout=5)
        assert not thread.is_alive()

        entered = threading.Event()

        def writer():
            with db.transaction() as conn:
                conn.exec_driver_sql("INSERT INTO probe(x) VALUES (2)")
                entered.set()
                time.sleep(0.15)

        thread = threading.Thread(target=writer)
        thread.start()
        assert entered.wait(timeout=5)
        db.timings.reset()
        with db.read() as conn:
            assert conn.exec_driver_sql("SELECT 1").scalar() == 1
        started = time.monotonic()
        with db.transaction() as conn:
            conn.exec_driver_sql("INSERT INTO probe(x) VALUES (3)")
        elapsed = time.monotonic() - started
        thread.join(timeout=5)
        assert elapsed >= 0.1
        stats = db.timing_stats()
        assert stats["transaction"]["count"] >= 1
        assert stats["transaction"]["lock_wait_ms"] >= 50
        assert stats["read"]["count"] >= 1
        assert "SELECT" not in str(stats)

        with pytest.raises(RuntimeError):
            with db.transaction() as conn:
                conn.exec_driver_sql("INSERT INTO probe(x) VALUES (4)")
                raise RuntimeError("rollback")
        with db.read() as conn:
            assert conn.exec_driver_sql("SELECT count(*) FROM probe WHERE x=4").scalar() == 0
        with pytest.raises(RuntimeError):
            with db.read() as conn:
                conn.exec_driver_sql("SELECT 1").fetchall()
                raise RuntimeError("rollback")
        assert db.ping() is True
        with db.transaction() as conn:
            conn.exec_driver_sql("INSERT INTO probe(x) VALUES (5)")
        with db.read() as conn:
            assert conn.exec_driver_sql("SELECT count(*) FROM probe WHERE x=5").scalar() == 1
    finally:
        db.dispose()


def test_file_backed_read_transaction_keeps_one_snapshot(tmp_path):
    db = _file_backend(tmp_path)
    try:
        db.create_all()
        with db.transaction() as conn:
            conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS snap(id INTEGER PRIMARY KEY, value INTEGER)")
            conn.exec_driver_sql("INSERT INTO snap(id,value) VALUES (1,1)")
        with db.read() as reader:
            first = reader.exec_driver_sql("SELECT value FROM snap WHERE id=1").scalar()
            with db.transaction() as writer:
                writer.exec_driver_sql("UPDATE snap SET value=2 WHERE id=1")
            second = reader.exec_driver_sql("SELECT value FROM snap WHERE id=1").scalar()
        assert first == second == 1
        with db.read() as conn:
            assert conn.exec_driver_sql("SELECT value FROM snap WHERE id=1").scalar() == 2
    finally:
        db.dispose()


def test_retention_batches_dependencies_and_preserves_protected(engine):
    settings = engine.settings
    settings.run_retention_days = 1
    now = now_ts()
    old = now - 3 * 86400
    cutoff_margin = now - 86400 + 60
    with engine.db.transaction() as conn:
        for i in range(201):
            _insert_run(conn, f"exp{i:03d}", created_at=old, updated_at=old,
                        finished_at=old + i * 0.001)
        _insert_run(conn, "cutoff_safe", created_at=old, updated_at=old, finished_at=cutoff_margin)
        _insert_run(conn, "interrupted_old", created_at=old, updated_at=old,
                    finished_at=old, status="interrupted")
        conn.execute(text(
            "INSERT INTO run_definitions(run_id,definition_json,definition_hash,revision)"
            " VALUES ('exp000','{}','h',1)"), {})
        conn.execute(text(
            "INSERT INTO run_definitions(run_id,definition_json,definition_hash,revision)"
            " VALUES ('cutoff_safe','{}','h',1)"), {})
        conn.execute(text(
            "INSERT INTO node_executions(execution_id,run_id,node_id,node_type,scope_key,"
            "status,attempt,created_at) VALUES ('exec-exp000','exp000','n','method','/','success',0,:now)"),
            {"now": old})
        conn.execute(text(
            "INSERT INTO execution_jobs(job_id,run_id,node_id,execution_id,status,attempts,"
            "max_attempts,available_at,lease_version,created_at,updated_at)"
            " VALUES ('job-exp000','exp000','n','exec-exp000','success',0,1,:now,0,:now,:now)"),
            {"now": old})
        conn.execute(text(
            "INSERT INTO execution_events(run_id,event_type,event_data_json,created_at)"
            " VALUES ('exp000','RUN_SUCCEEDED','{}',:now)"), {"now": old})
        event_id = conn.scalar(text(
            "SELECT id FROM execution_events WHERE run_id='exp000' ORDER BY id DESC LIMIT 1"))
        conn.execute(text(
            "INSERT INTO notification_deliveries(delivery_id,subscription_id,event_id,payload_json,"
            "status,attempts,available_at,created_at)"
            " VALUES ('del-exp000','sub',:eid,'{}','delivered',1,:now,:now)"), {"eid": event_id, "now": old})
        conn.execute(text(
            "INSERT INTO stream_sessions(stream_id,run_id,route_id,mode,state,options_json,owner_epoch,"
            "opened_at,last_data_at,last_seq,byte_count,event_count)"
            " VALUES ('stream-exp000','exp000','r','raw','open','{}','epoch',:now,:now,1,10,1)"),
            {"now": old})
        conn.execute(text(
            "INSERT INTO stream_events(stream_id,seq,event_name,data_json,wire_bytes,created_at)"
            " VALUES ('stream-exp000',1,'message','\"abc\"',10,:now)"), {"now": old})
        conn.execute(text(
            "INSERT INTO debug_test_runs(run_id,test_id,status,started_at)"
            " VALUES ('exp000','t1','success',:now)"), {"now": old})
        conn.execute(text(
            "INSERT INTO idempotency_keys(id,scope,key,request_hash,run_id,response_body_mode,created_at)"
            " VALUES ('idem-1','task','key','h','exp000','json',:now)"), {"now": old})
    retained_before = None
    with engine.db.read() as conn:
        retained_before = conn.scalar(text("SELECT retained FROM stream_budget"))
    artifact = engine.artifact_service.store("a.txt", b"artifact", run_id="exp000", ttl_seconds=10**6)
    artifact_id = artifact["artifact_id"]

    assert run_retention(engine.db, settings, engine.artifact_service) == 200
    assert run_retention(engine.db, settings, engine.artifact_service) == 1
    assert run_retention(engine.db, settings, engine.artifact_service) == 0

    with engine.db.read() as conn:
        remaining = set(conn.scalars(text("SELECT run_id FROM runs")).all())
        assert remaining == {"cutoff_safe", "interrupted_old"}
        for table in ("run_definitions", "node_executions", "execution_jobs", "execution_events",
                      "notification_deliveries", "stream_sessions", "stream_events",
                      "debug_test_runs"):
            assert conn.scalar(text(f"SELECT count(*) FROM {table} WHERE "
                                    + ("run_id='exp000'" if table not in ("stream_events", "notification_deliveries")
                                       else ("stream_id='stream-exp000'" if table == "stream_events"
                                             else "delivery_id='del-exp000'")))) == 0
        assert conn.scalar(text("SELECT count(*) FROM run_definitions WHERE run_id='cutoff_safe'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM idempotency_keys WHERE id='idem-1'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM artifacts WHERE artifact_id=:a"), {"a": artifact_id}) == 0
        assert conn.scalar(text("SELECT retained FROM stream_budget")) == retained_before - 10
        assert conn.scalar(text("SELECT count(*) FROM artifact_unlinks WHERE artifact_id=:a"), {"a": artifact_id}) == 0
    import os
    assert not os.path.exists(engine.artifact_service._file_path(artifact_id))
    assert engine.artifact_service.sweep() == 0


def test_retention_mid_batch_failure_rolls_back_candidate(engine, monkeypatch):
    settings = engine.settings
    settings.run_retention_days = 1
    now = now_ts()
    old = now - 3 * 86400
    with engine.db.transaction() as conn:
        for i in range(3):
            _insert_run(conn, f"fail{i}", created_at=old, updated_at=old, finished_at=old + i)
            conn.execute(text(
                "INSERT INTO node_executions(execution_id,run_id,node_id,node_type,scope_key,"
                "status,attempt,created_at) VALUES (:eid,:rid,'n','method','/','success',0,:now)"),
                {"eid": f"exec-fail{i}", "rid": f"fail{i}", "now": old})
            conn.execute(text(
                "INSERT INTO execution_events(run_id,event_type,event_data_json,created_at)"
                " VALUES (:rid,'NODE_SUCCEEDED','{}',:now)"), {"rid": f"fail{i}", "now": old})
        conn.exec_driver_sql(
            "CREATE TRIGGER fault_retention BEFORE DELETE ON node_executions"
            " WHEN OLD.run_id='fail1' BEGIN SELECT RAISE(ABORT,'injected'); END")
    with pytest.raises(Exception):
        run_retention(engine.db, settings, engine.artifact_service)
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM runs WHERE run_id='fail1'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM node_executions WHERE run_id='fail1'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM execution_events WHERE run_id='fail1'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM runs WHERE run_id='fail0'")) == 0
    with engine.db.transaction() as conn:
        conn.exec_driver_sql("DROP TRIGGER fault_retention")
    assert run_retention(engine.db, settings, engine.artifact_service) == 2


def test_retention_unlink_failure_retries_after_commit(engine, monkeypatch):
    settings = engine.settings
    settings.run_retention_days = 1
    now = now_ts()
    old = now - 3 * 86400
    with engine.db.transaction() as conn:
        _insert_run(conn, "unlink1", created_at=old, updated_at=old, finished_at=old)
    artifact = engine.artifact_service.store("b.txt", b"content", run_id="unlink1", ttl_seconds=10**6)
    artifact_id = artifact["artifact_id"]
    original = engine.artifact_service.remove_file

    def fail_unlink(_artifact_id):
        raise PermissionError("injected")

    monkeypatch.setattr(engine.artifact_service, "remove_file", fail_unlink)
    assert run_retention(engine.db, settings, engine.artifact_service) == 1
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM artifact_unlinks WHERE artifact_id=:a"),
                           {"a": artifact_id}) == 1
    monkeypatch.setattr(engine.artifact_service, "remove_file", original)
    assert engine.artifact_service.sweep() >= 1
    assert engine.artifact_service.sweep() == 0
    import os
    assert not os.path.exists(engine.artifact_service._file_path(artifact_id))


def test_recovery_due_pages_orphan_and_healthy_rows_do_not_write(engine):
    from tests.test_backend_recovery import _submit

    engine.settings.max_concurrent_runs = 200
    for i in range(102):
        _submit(engine, simple_log_task(f"probe{i}"))
    with engine.db.read() as conn:
        ordered = conn.scalars(text(
            "SELECT run_id FROM runs WHERE status IN ('pending','running','waiting','cancelling')"
            " ORDER BY run_id")).all()
    target = ordered[101]
    with engine.db.transaction() as conn:
        conn.execute(text("DELETE FROM execution_jobs WHERE run_id=:rid"), {"rid": target})

    counts = {"write": 0}

    @event.listens_for(engine.db.engine, "before_cursor_execute")
    def spy(conn, cursor, statement, params, context, many):
        if statement.split()[0].upper() in ("INSERT", "UPDATE", "DELETE", "REPLACE"):
            counts["write"] += 1

    try:
        engine.backend._recovery_cursor = ""
        repaired = engine.backend.recover_due()
        assert target not in repaired
        first = dict(engine.backend.recovery_counts)
        assert first["scanned"] == 100 and first["suspected"] == 0
        assert first["repaired"] == 0 and first["skipped"] == 0
        repaired = engine.backend.recover_due()
        second = dict(engine.backend.recovery_counts)
        assert target in repaired
        assert second["scanned"] == 2 and second["suspected"] >= 1 and second["repaired"] >= 1
        assert engine.backend.get_run_status(target)["status"] == "interrupted"

        # Next rotating page is healthy and must not issue repair writes.
        engine.backend._recovery_cursor = ""
        counts["write"] = 0
        assert engine.backend.recover_due() == []
        third = dict(engine.backend.recovery_counts)
        assert third["scanned"] == 100 and third["suspected"] == 0
        assert counts["write"] == 0
    finally:
        event.remove(engine.db.engine, "before_cursor_execute", spy)
