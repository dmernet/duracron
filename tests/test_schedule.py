"""Schedule service, Cron tick, misfire/overlap policies and API tests (spec 9.4, 11.5)."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest


from sqlalchemy import text

from support import (
    edge,
    end_node,
    log_node,
    method_node,
    poll_run,
    publish,
    start_node,
    start_run,
)


TICK_NOW = 1704067230.0


@pytest.fixture(autouse=True)
def fixed_scheduler_clock(monkeypatch):
    monkeypatch.setattr("app.scheduler.service.time", SimpleNamespace(time=lambda: TICK_NOW))


def _schedule_task(task_id: str = "sched_task", *, with_delay: float | None = None) -> dict:
    nodes = [start_node()]
    chain = ["start"]
    if with_delay is not None:
        nodes.append(method_node("wait", "core.delay", inputs={"seconds": with_delay}))
        chain.append("wait")
    nodes.append(log_node("log1", "scheduled run", {"$ref": "input"}))
    nodes.append(end_node(output_mapping={"input": {"$ref": "input"}}))
    chain += ["log1", "end"]
    edges = [edge(a, b) for a, b in zip(chain, chain[1:])]
    return {
        "task_id": task_id, "name": task_id, "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api", "schedule"],
        "input_schema": {"type": "object", "properties": {"label": {"type": "string"}}},
        "nodes": nodes, "edges": edges,
    }


def _create_schedule(client, **overrides) -> dict:
    body = {
        "name": "every minute",
        "cron_expression": "* * * * *",
        "timezone": "UTC",
        "task_id": "sched_task",
        "task_version": "1.0.0",
        "input": {"label": "x"},
        "enabled": True,
        "misfire_policy": "skip",
        "overlap_policy": "skip",
    }
    body.update(overrides)
    r = client.post("/schedules", json=body)
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _force_next(engine, schedule_id: str, ts: float) -> None:
    with engine.db.transaction() as conn:
        conn.execute(
            text("UPDATE schedules SET next_fire_at=:ts WHERE schedule_id=:sid"),
            {"ts": ts, "sid": schedule_id},
        )


def _schedule_row(engine, schedule_id: str) -> dict:
    with engine.db.read() as conn:
        row = conn.execute(text("SELECT * FROM schedules WHERE schedule_id=:sid"), {"sid": schedule_id}).fetchone()
    return dict(row._mapping)


def _runs_for_schedule(client, sid: str) -> list[dict]:
    items = client.get("/runs", params={"trigger_source": "schedule", "page_size": 100}).json()["data"]["items"]
    return [r for r in items if r.get("trigger_ref") == sid]


# ---------------------------------------------------------------------------
# CRUD & validation
# ---------------------------------------------------------------------------
def test_schedule_crud_and_validation(api):
    client, engine = api.client, api.engine
    publish(client, _schedule_task())

    s = _create_schedule(client)
    sid = s["schedule_id"]
    assert s["enabled"] is True and s["misfire_policy"] == "skip" and s["overlap_policy"] == "skip"
    assert s["task_id"] == "sched_task" and s["input"] == {"label": "x"}
    assert s["last_fire_at"] is None and s["next_fire_at"] is not None
    from datetime import datetime
    nxt = datetime.fromisoformat(s["next_fire_at"].replace("Z", "+00:00")).timestamp()
    assert nxt > time.time()

    # disabled schedule has no next fire time
    disabled = _create_schedule(client, name="disabled", enabled=False)
    assert disabled["next_fire_at"] is None

    # list & filters
    all_items = client.get("/schedules").json()["data"]
    assert all_items["total"] == 2
    assert client.get("/schedules", params={"enabled": "true"}).json()["data"]["total"] == 1
    assert client.get("/schedules", params={"enabled": "false"}).json()["data"]["total"] == 1
    assert client.get("/schedules", params={"task_id": "sched_task"}).json()["data"]["total"] == 2
    assert client.get(f"/schedules/{sid}").json()["data"]["schedule_id"] == sid

    # update fields
    new_cron = "*/5 * * * *"
    upd = client.put(f"/schedules/{sid}", json={"name": "every 5m", "cron_expression": new_cron,
                                                "overlap_policy": "allow", "input": {"label": "y"}})
    assert upd.status_code == 200, upd.text
    ud = upd.json()["data"]
    assert ud["name"] == "every 5m" and ud["cron_expression"] == new_cron
    assert ud["overlap_policy"] == "allow" and ud["input"] == {"label": "y"}
    assert ud["next_fire_at"] is not None

    # enable/disable endpoints
    dis = client.post(f"/schedules/{sid}/disable").json()["data"]
    assert dis["enabled"] is False and dis["next_fire_at"] is None
    assert client.post(f"/schedules/{sid}/disable").json()["data"]["enabled"] is False
    en = client.post(f"/schedules/{sid}/enable").json()["data"]
    assert en["enabled"] is True and en["next_fire_at"] is not None
    assert client.post(f"/schedules/{sid}/enable").json()["data"]["enabled"] is True

    # validation errors
    invalid_cron = client.post("/schedules", json={
        "name": "bad", "cron_expression": "not a cron", "task_id": "sched_task", "task_version": "1.0.0",
    })
    assert invalid_cron.status_code == 422
    assert invalid_cron.json()["error"]["code"] == "SCHEDULE_INVALID_CRON"
    for field, patch in [
        ("timezone", {"timezone": "Mars/Olympus"}),
        ("misfire_policy", {"misfire_policy": "replay_all"}),
        ("overlap_policy", {"overlap_policy": "queue"}),
        ("name", {"name": ""}),
        ("task_version", {"task_version": ""}),
        ("input", {"input": ["not", "object"]}),
    ]:
        body = {"name": "v", "cron_expression": "* * * * *", "task_id": "sched_task",
                "task_version": "1.0.0", "input": {}}
        body.update(patch)
        r = client.post("/schedules", json=body)
        assert r.status_code == 422, (field, r.text)
        assert r.json()["error"]["code"] == "SCHEDULE_INVALID", (field, r.text)
    unknown = client.post("/schedules", json={
        "name": "u", "cron_expression": "* * * * *", "task_id": "sched_task", "task_version": "1.0.0",
        "extra": 1,
    })
    assert unknown.status_code == 422 and unknown.json()["error"]["code"] == "SCHEDULE_INVALID"

    # unknown task version / unpublished task / schema violation
    missing = client.post("/schedules", json={
        "name": "m", "cron_expression": "* * * * *", "task_id": "sched_task", "task_version": "9.9.9",
    })
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "TASK_VERSION_NOT_FOUND"
    draft_task = _schedule_task("sched_draft")
    assert client.post("/tasks", json=draft_task).status_code == 201
    unpub = client.post("/schedules", json={
        "name": "m", "cron_expression": "* * * * *", "task_id": "sched_draft", "task_version": "1.0.0",
    })
    assert unpub.status_code == 409 and unpub.json()["error"]["code"] == "TASK_VERSION_NOT_PUBLISHED"
    bad_input = client.post("/schedules", json={
        "name": "m", "cron_expression": "* * * * *", "task_id": "sched_task", "task_version": "1.0.0",
        "input": {"label": 123},
    })
    assert bad_input.status_code == 422 and bad_input.json()["error"]["code"] == "TASK_VALIDATION_ERROR"
    assert any(d.get("code") == "INPUT_SCHEMA_VIOLATION" for d in bad_input.json()["error"]["details"])

    # update with invalid cron / unknown task
    bad_upd = client.put(f"/schedules/{sid}", json={"cron_expression": "bad"})
    assert bad_upd.status_code == 422 and bad_upd.json()["error"]["code"] == "SCHEDULE_INVALID_CRON"
    bad_upd2 = client.put(f"/schedules/{sid}", json={"task_version": "9.9.9"})
    assert bad_upd2.status_code == 404

    # delete + 404
    assert client.delete(f"/schedules/{sid}").json()["data"]["deleted"] is True
    assert client.get(f"/schedules/{sid}").status_code == 404
    assert client.delete(f"/schedules/{sid}").status_code == 404
    assert client.put(f"/schedules/{sid}", json={"name": "x"}).status_code == 404
    assert client.get("/schedules").json()["data"]["total"] == 1


# ---------------------------------------------------------------------------
# Tick semantics
# ---------------------------------------------------------------------------
def test_tick_fires_due_schedule_with_idempotency_and_advances_next_fire(api):
    client, engine = api.client, api.engine
    publish(client, _schedule_task())
    s = _create_schedule(client)
    sid = s["schedule_id"]
    due_ts = TICK_NOW - 1.0
    _force_next(engine, sid, due_ts)

    fired = engine.schedule_service.tick()
    assert len(fired) == 1, fired
    rec = fired[0]
    assert rec["schedule_id"] == sid and rec["skipped_reason"] is None
    assert abs(rec["scheduled_time"] - due_ts) < 0.01
    rid = rec["run_id"]
    assert rid and rec.get("duplicate") is False

    runs = _runs_for_schedule(client, sid)
    assert len(runs) == 1
    run = poll_run(client, rid)
    assert run["status"] == "success"
    assert run["trigger_source"] == "schedule" and run["trigger_ref"] == sid
    assert run["idempotency_scope"] == "schedule"
    assert run["idempotency_key"] == f"{sid}:{int(due_ts)}"
    assert run["output"] == {"input": {"label": "x"}}

    row = _schedule_row(engine, sid)
    assert row["last_fire_at"] is not None
    assert row["next_fire_at"] > TICK_NOW

    # not due anymore -> no fire
    assert engine.schedule_service.tick() == []

    # replaying the same fire time (e.g. crash after run creation) is idempotent
    _force_next(engine, sid, due_ts)
    fired2 = engine.schedule_service.tick()
    assert len(fired2) == 1
    assert fired2[0]["duplicate"] is True and fired2[0]["run_id"] == rid
    assert len(client.get("/runs", params={"trigger_source": "schedule"}).json()["data"]["items"]) == 1
    assert _schedule_row(engine, sid)["next_fire_at"] > TICK_NOW


def test_disabled_schedule_is_not_fired(api):
    client, engine = api.client, api.engine
    publish(client, _schedule_task())
    s = _create_schedule(client, enabled=False)
    sid = s["schedule_id"]
    _force_next(engine, sid, TICK_NOW - 1.0)
    assert engine.schedule_service.tick() == []
    assert _runs_for_schedule(client, sid) == []
    # enabling recomputes a future next_fire_at (does not fire the past timestamp)
    en = client.post(f"/schedules/{sid}/enable").json()["data"]
    assert en["next_fire_at"] is not None
    assert engine.schedule_service.tick() == []
    assert _runs_for_schedule(client, sid) == []


def test_misfire_policy_skip_and_run_once(api):
    client, engine = api.client, api.engine
    publish(client, _schedule_task())
    skip_s = _create_schedule(client, name="skip", misfire_policy="skip")
    once_s = _create_schedule(client, name="once", misfire_policy="run_once")
    old_ts = TICK_NOW - 300.0  # 5 minutes in the past -> multiple missed fires for '* * * * *'
    _force_next(engine, skip_s["schedule_id"], old_ts)
    _force_next(engine, once_s["schedule_id"], old_ts)

    fired = engine.schedule_service.tick()
    by_sid = {f["schedule_id"]: f for f in fired}
    assert by_sid[skip_s["schedule_id"]]["skipped_reason"] == "misfire_skip"
    assert "run_id" not in by_sid[skip_s["schedule_id"]]
    assert _runs_for_schedule(client, skip_s["schedule_id"]) == []

    once = by_sid[once_s["schedule_id"]]
    assert once["skipped_reason"] is None
    once_ts = once["scheduled_time"]
    assert old_ts < once_ts <= TICK_NOW
    assert once_ts == max(once_ts, old_ts)
    rid = once["run_id"]
    runs = _runs_for_schedule(client, once_s["schedule_id"])
    assert len(runs) == 1 and runs[0]["run_id"] == rid
    assert runs[0]["idempotency_key"] == f"{once_s['schedule_id']}:{int(once_ts)}"
    poll_run(client, rid)
    for sid in (skip_s["schedule_id"], once_s["schedule_id"]):
        row = _schedule_row(engine, sid)
        assert row["next_fire_at"] > TICK_NOW
        assert row["last_fire_at"] is not None


def test_overlap_policy_skip_and_allow(api):
    client, engine = api.client, api.engine
    publish(client, _schedule_task("sched_slow", with_delay=0.7))
    skip_s = _create_schedule(client, name="skip", task_id="sched_slow", overlap_policy="skip")
    allow_s = _create_schedule(client, name="allow", task_id="sched_slow", overlap_policy="allow")

    # first fire for both schedules -> two active runs (integer second inside the misfire grace window)
    due1 = int(TICK_NOW) - 1
    _force_next(engine, skip_s["schedule_id"], due1)
    _force_next(engine, allow_s["schedule_id"], due1)
    fired1 = engine.schedule_service.tick()
    assert len(fired1) == 2
    first_runs = {f["schedule_id"]: f["run_id"] for f in fired1}
    assert all(first_runs.values())
    for rid in first_runs.values():
        assert client.get(f"/runs/{rid}").json()["data"]["status"] in ("pending", "running", "waiting")

    # second due fire while the runs are still active (distinct integer fire time)
    due2 = int(TICK_NOW)
    assert due2 != due1
    _force_next(engine, skip_s["schedule_id"], due2)
    _force_next(engine, allow_s["schedule_id"], due2)
    fired2 = engine.schedule_service.tick()
    by_sid = {f["schedule_id"]: f for f in fired2}
    skip_rec = by_sid[skip_s["schedule_id"]]
    assert skip_rec["skipped_reason"] == "overlap_skip"
    assert "run_id" not in skip_rec
    allow_rec = by_sid[allow_s["schedule_id"]]
    assert allow_rec["skipped_reason"] is None and allow_rec["run_id"] != first_runs[allow_s["schedule_id"]]

    for f in fired1 + fired2:
        if f.get("run_id"):
            poll_run(client, f["run_id"])
    assert len(_runs_for_schedule(client, skip_s["schedule_id"])) == 1
    assert len(_runs_for_schedule(client, allow_s["schedule_id"])) == 2


def test_concurrency_limit_defers_schedule_fire(settings_factory):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory(max_concurrent_runs=1)
    engine = Engine(settings)
    app = create_app(settings=settings, engine=engine)
    with TestClient(app) as client:
        publish(client, _schedule_task("sched_blocker", with_delay=0.6))
        publish(client, _schedule_task("sched_task"))
        # occupy the only concurrency slot
        busy = start_run(client, "sched_blocker", input_data={"label": "busy"})["run"]["run_id"]
        s = _create_schedule(client)
        sid = s["schedule_id"]
        due = TICK_NOW - 0.5
        _force_next(engine, sid, due)
        fired = engine.schedule_service.tick()
        assert fired == []
        row = _schedule_row(engine, sid)
        assert row["last_fire_at"] is None and abs(row["next_fire_at"] - due) < 0.01
        # slot frees up -> the still-due schedule fires on next tick
        poll_run(client, busy)
        fired = engine.schedule_service.tick()
        assert len(fired) == 1 and fired[0]["run_id"]
        run = poll_run(client, fired[0]["run_id"])
        assert run["status"] == "success"


def test_multiple_schedules_fire_independently(api):
    client, engine = api.client, api.engine
    publish(client, _schedule_task())
    s1 = _create_schedule(client, name="one", input={"label": "one"})
    s2 = _create_schedule(client, name="two", input={"label": "two"})
    now = TICK_NOW
    _force_next(engine, s1["schedule_id"], now - 0.8)
    _force_next(engine, s2["schedule_id"], now - 0.4)
    fired = engine.schedule_service.tick()
    assert {f["schedule_id"] for f in fired} == {s1["schedule_id"], s2["schedule_id"]}
    runs = [poll_run(client, f["run_id"]) for f in fired]
    outputs = sorted(r["output"]["input"]["label"] for r in runs)
    assert outputs == ["one", "two"]
    assert all(r["status"] == "success" for r in runs)
