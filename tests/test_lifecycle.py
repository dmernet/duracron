"""Lifecycle invariants across the scheduler, checkpoint and job boundaries."""
import time
from contextlib import contextmanager

import pytest
from sqlalchemy import text

from app.core.errors import EngineError
from app.execution.builtin import checkpoints
from tests.test_backend_recovery import _submit
from tests.test_waits_signals import _task_with_method
from tests.test_schedule import _create_schedule, _force_next, _schedule_row, _schedule_task
from tests.support import publish, simple_log_task


def suspend(engine, deadline):
    rid = _submit(engine, _task_with_method("approval", "core.wait_for_signal", "1.0.0",
                                            {"signal_name": "go", "timeout_seconds": 60}))
    job = engine.backend.claim_job("worker", 30)
    engine.backend.commit_leaf_wait(job, "worker", job.lease_version, "signal", "go", deadline, {})
    return rid


@pytest.mark.parametrize("cancel", [True, False])
def test_terminal_clears_wait_and_rejects_new_signal(engine, cancel):
    rid = suspend(engine, time.time() + 60)
    if cancel:
        engine.backend.cancel_run(rid)
    else:
        with engine.db.transaction() as conn:
            conn.execute(text("UPDATE runs SET run_timeout_at=0 WHERE run_id=:rid"), {"rid": rid})
        engine.backend.timeout_due_runs()
    run = engine.run_service.get_run(rid)
    assert run["status"] == ("cancelled" if cancel else "failed")
    assert run["waiting_for"] == []
    state = engine.backend.get_execution_state(rid)
    assert state["terminal"]["status"] == run["status"]
    assert not state["scopes"]["root"]["pending"]
    with engine.db.read() as conn:
        node = conn.execute(text("SELECT * FROM node_executions WHERE node_id='wait1'")).one()
        assert node.status == ("cancelled" if cancel else "timeout")
        assert node.wait_kind is node.wait_signal_name is node.wait_deadline_at is None
        assert conn.execute(text("SELECT COUNT(*) FROM execution_jobs WHERE status IN ('pending','running')")).scalar() == 0
    with pytest.raises(EngineError, match="cannot accept"):
        engine.backend.deliver_signal(rid, "go", "late", {}, "hash")
    assert engine.backend.process_due_waits() == 0


def test_cancellation_between_wait_scan_and_write(engine, monkeypatch):
    rid = suspend(engine, 0)
    original = engine.db.transaction

    @contextmanager
    def interleave():
        monkeypatch.setattr(engine.db, "transaction", original)
        engine.backend.cancel_run(rid)
        with original() as conn:
            yield conn

    monkeypatch.setattr(engine.db, "transaction", interleave)
    assert engine.backend.process_due_waits() == 0
    assert engine.run_service.get_run(rid)["status"] == "cancelled"


def test_signal_deadline_before_recovery(engine):
    rid = suspend(engine, 0)
    with pytest.raises(EngineError) as err:
        engine.backend.deliver_signal(rid, "go", "late", {}, "hash")
    assert err.value.code == "SIGNAL_NOT_EXPECTED"
    assert engine.backend.process_due_waits() == 1
    assert engine.backend.process_due_waits() == 0


def test_signal_replay_after_success(engine):
    rid = suspend(engine, time.time() + 60)
    args = (rid, "go", "first", {}, "hash")
    assert engine.backend.deliver_signal(*args)["node_id"] == "wait1"
    replay = engine.backend.deliver_signal(*args)
    assert replay["duplicate"] and replay["node_id"] == "wait1"
    with engine.db.read() as conn:
        assert conn.execute(text("SELECT count(*) FROM management_audit WHERE action='RUN_SIGNAL'")).scalar() == 1


def test_expired_before_recovery(engine):
    _submit(engine, simple_log_task("expired"))
    job = engine.backend.claim_job("worker", 30)
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE execution_jobs SET locked_until=0"))
    assert not engine.backend.renew_lease(job.job_id, "worker", job.lease_version, 10)
    assert engine.backend.commit_leaf_success(job, "worker", job.lease_version, {}).status == "lease_lost"


def test_checkpoint_codec_and_dedup(engine):
    rid = _submit(engine, simple_log_task("snap"))
    state = engine.backend.get_execution_state(rid)
    engine.settings.checkpoint_keep = 2
    state["large"] = "⚙⚙" * 20000
    for n in range(5):
        state["counter"] = n
        v = engine.backend.save_checkpoint(rid, state)
        assert engine.backend.save_checkpoint(rid, state) == v
    assert engine.backend.get_execution_state(rid) == state
    with engine.db.read() as conn:
        rows = conn.execute(text("SELECT * FROM execution_checkpoints ORDER BY checkpoint_version")).all()
        assert [r.checkpoint_version for r in rows] == [v-1, v]
        assert len(rows[-1].execution_state_json) < 5000
    assert checkpoints.decode('{"format":1}') == {"format": 1}
    assert checkpoints.decode('{"$duracron.zlib.v1":"bad!"}') is None


@pytest.mark.parametrize("temporary", [True, False])
def test_schedule_creation_failure(api, monkeypatch, temporary):
    engine = api.engine
    publish(api.client, _schedule_task())
    sid = _create_schedule(api.client)["schedule_id"]
    due = time.time() - .01
    _force_next(engine, sid, due)
    service = engine.schedule_service

    def fail(*args, **kwargs):
        raise EngineError("UNAVAILABLE", "error", http_status=503 if temporary else 422)

    with monkeypatch.context() as patch:
        patch.setattr(service.run_service, "create_run_from_task", fail)
        assert service.tick()[0]["error"]["code"] == "UNAVAILABLE"
    row = _schedule_row(engine, sid)
    assert row["next_fire_at"] == due and row["enabled"] == temporary
    if temporary:
        from types import SimpleNamespace
        monkeypatch.setattr("app.scheduler.service.time", SimpleNamespace(time=lambda: due + 120))
        assert service.tick()[0]["scheduled_time"] == due
        assert _schedule_row(engine, sid)["next_fire_at"] > due


def test_parallel_wait_cancel_while_sibling_running(engine):
    from tests.test_flow_control import _parallel_task
    rid = _submit(engine, _parallel_task("parallel_wait", "continue"))
    jobs = [engine.backend.claim_job("worker", 30) for _ in range(2)]
    active, waiting = sorted(jobs, key=lambda j: j.node_id)
    engine.backend.commit_leaf_wait(waiting, "worker", waiting.lease_version, "delay", None, time.time()+60, {})
    assert engine.backend.cancel_run(rid)["status"] == "cancelling"
    assert not engine.run_service.get_run(rid)["waiting_for"]
    outcome = engine.backend.commit_leaf_success(active, "worker", active.lease_version, {})
    assert outcome.run_status == "cancelled"
    assert engine.backend.get_execution_state(rid)["terminal"]["status"] == "cancelled"


def test_deadline_wins_over_worker_commit(engine):
    rid = _submit(engine, simple_log_task("late_commit"))
    job = engine.backend.claim_job("worker", 30)
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE runs SET run_timeout_at=0 WHERE run_id=:rid"), {"rid": rid})
    assert engine.backend.commit_leaf_success(job, "worker", job.lease_version, {}).status == "lease_lost"
    assert engine.run_service.get_run(rid)["error"]["code"] == "RUN_TIMEOUT"


def test_compressed_approval_survives_reopen(engine):
    from app.engine import Engine
    engine.settings.checkpoint_compress_bytes = 1
    rid = suspend(engine, time.time() + 60)
    engine.db.dispose()
    reopened = Engine(engine.settings)
    try:
        reopened.backend.recover_all()
        reopened.backend.deliver_signal(rid, "go", "resume", {}, "hash")
        assert reopened.backend.get_execution_state(rid)["terminal"]["status"] == "success"
    finally:
        reopened.db.dispose()


def test_retention_retries_failed_unlink(engine, monkeypatch):
    from pathlib import Path
    from app.stats import run_retention
    engine.settings.run_retention_days = 1
    rid = _submit(engine, simple_log_task("purge"))
    engine.backend.cancel_run(rid)
    service = engine.artifact_service
    aid = service.store("owned.txt", b"hello", run_id=rid)["artifact_id"]
    path = Path(service._file_path(aid))
    other = service.store("other.txt", b"keep")["artifact_id"]
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE runs SET finished_at=0 WHERE run_id=:rid"), {"rid": rid})

    def fail(_):
        raise PermissionError("busy")

    with monkeypatch.context() as patch:
        patch.setattr(service, "remove_file", fail)
        assert run_retention(engine.db, engine.settings, service) == 1
    assert path.exists() and not service.artifact_exists(aid)
    assert service.sweep() == 1
    assert not path.exists()
    assert service.read(other) == b"keep"
