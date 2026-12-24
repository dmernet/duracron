"""Tests for document 10: concurrency, queue, and scheduler control."""
from __future__ import annotations

from app.core.errors import TASK_CONCURRENCY_LIMIT_EXCEEDED
from tests.support import method_node, simple_log_task


def test_per_task_concurrency_limit(engine):
    task = simple_log_task("conc_task")
    task["settings"] = {"max_concurrent_runs": 1}
    # block the single method so the first run stays active
    task["nodes"][1]["config"] = {"method_id": "core.delay", "method_version": "1.0.0",
                                  "inputs": {"seconds": 30}}
    engine.task_service.create_task(task)
    engine.task_service.publish("conc_task", "1.0.0")
    engine.run_service.create_run_from_task("conc_task", "1.0.0", {})
    try:
        engine.run_service.create_run_from_task("conc_task", "1.0.0", {})
        raise AssertionError("expected TASK_CONCURRENCY_LIMIT_EXCEEDED")
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", None) == TASK_CONCURRENCY_LIMIT_EXCEEDED


def test_queue_pause_resume_and_inspection(client):
    r = client.get("/api/v1/queue")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["queue_paused"] is False
    assert data["scheduler_paused"] is False
    assert "active_runs" in data and "pending_jobs" in data
    # pause
    r = client.post("/api/v1/queue/pause", json={})
    assert r.status_code == 200
    assert r.json()["data"]["queue_paused"] is True
    # inspection reflects paused
    assert client.get("/api/v1/queue").json()["data"]["queue_paused"] is True
    # resume
    r = client.post("/api/v1/queue/resume", json={})
    assert r.json()["data"]["queue_paused"] is False


def test_scheduler_pause_all(client):
    r = client.post("/api/v1/schedules/pause-all", json={})
    assert r.json()["data"]["scheduler_paused"] is True
    assert client.get("/api/v1/queue").json()["data"]["scheduler_paused"] is True
    r = client.post("/api/v1/schedules/resume-all", json={})
    assert r.json()["data"]["scheduler_paused"] is False


def test_queue_flag_persists_across_restart(settings_factory):
    from app.engine import Engine
    s = settings_factory()
    eng0 = Engine(s)
    eng0.db.dispose()
    # set flag directly via db
    from app.runtime import QUEUE_PAUSED, set_flag
    eng0 = Engine(s)
    set_flag(eng0.db, QUEUE_PAUSED, True)
    eng0.db.dispose()
    # restart
    from app.runtime import get_flag
    eng1 = Engine(s)
    assert get_flag(eng1.db, QUEUE_PAUSED) is True
    eng1.db.dispose()


def test_queue_rejects_invalid_body(client):
    r = client.post("/api/v1/queue/pause", json={"bad": 1})
    assert r.status_code == 400
