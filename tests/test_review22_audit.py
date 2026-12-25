"""22D.1 audit records written inside the owning mutation transaction."""
import sqlite3

import pytest
from sqlalchemy import text

from support import TESTKIT_MANIFEST, kit_zip, poll_run, publish, simple_log_task
from test_schedule import _create_schedule, _schedule_task


def _audits(engine, action=None):
    with engine.db.read() as conn:
        if action:
            rows = conn.execute(
                text("SELECT * FROM management_audit WHERE action=:a ORDER BY audit_id"), {"a": action}
            ).mappings().all()
        else:
            rows = conn.execute(text("SELECT * FROM management_audit ORDER BY audit_id")).mappings().all()
    return [dict(r) for r in rows]


def _headers(actor, request_id):
    return {"X-Actor-Id": actor, "X-Request-Id": request_id}


def _sqlite_path(settings):
    url = settings.database_url
    assert url.startswith("sqlite:///")
    return url[len("sqlite:///"):]


def _fresh_counts(settings):
    conn = sqlite3.connect(_sqlite_path(settings))
    try:
        runs = conn.execute("SELECT count(*) FROM runs").fetchone()[0]
        audits = conn.execute("SELECT count(*) FROM management_audit").fetchone()[0]
        plugins = conn.execute("SELECT count(*) FROM plugin_versions").fetchone()[0]
    finally:
        conn.close()
    return runs, audits, plugins


@pytest.mark.parametrize("prefix,slug", [("", "legacy"), ("/api/v1", "v1")])
def test_run_and_rerun_audit_owned_by_winning_insert(client, prefix, slug):
    engine = client.app.state.engine
    publish(client, simple_log_task("audit_run"))
    response = client.post(
        f"{prefix}/tasks/audit_run/versions/1.0.0/run", json={},
        headers=_headers(f"alice-{slug}", f"req-run-{slug}"),
    )
    assert response.status_code == 201, response.text
    run_id = response.json()["data"]["run"]["run_id"]
    rows = [r for r in _audits(engine, "TASK_RUN") if r["resource_id"] == run_id]
    assert len(rows) == 1
    assert (rows[0]["actor"], rows[0]["request_id"]) == (f"alice-{slug}", f"req-run-{slug}")
    assert rows[0]["resource_type"] == "run" and rows[0]["outcome"] == "success"

    created = client.post(
        f"{prefix}/tasks", json=simple_log_task(f"audit_draft_{slug}"),
        headers=_headers(f"draft-{slug}", f"req-create-{slug}"),
    )
    assert created.status_code == 201, created.text
    draft = client.post(
        f"{prefix}/tasks/audit_draft_{slug}/versions/1.0.0/run?mode=draft", json={},
        headers=_headers(f"draft-{slug}", f"req-draft-{slug}"),
    )
    assert draft.status_code == 201, draft.text
    draft_id = draft.json()["data"]["run"]["run_id"]
    test_rows = [r for r in _audits(engine, "TASK_TEST_RUN") if r["resource_id"] == draft_id]
    assert len(test_rows) == 1
    assert test_rows[0]["actor"] == f"draft-{slug}"
    with engine.db.read() as conn:
        events = conn.scalar(text(
            "SELECT count(*) FROM execution_events WHERE run_id=:r AND event_type='TASK_TEST_RUN_STARTED'"
        ), {"r": draft_id})
    assert events == 1

    poll_run(client, run_id)
    rerun_path = f"/api/v1/runs/{run_id}/rerun"
    first = client.post(rerun_path, json={}, headers={
        **_headers(f"rerun-{slug}", f"req-rerun-{slug}"), "Idempotency-Key": f"rerun-{slug}",
    })
    assert first.status_code == 201, first.text
    new_id = first.json()["data"]["run"]["run_id"]
    assert new_id != run_id
    rerun_rows = [r for r in _audits(engine, "RUN_RERUN") if r["resource_id"] == new_id]
    assert len(rerun_rows) == 1
    assert (rerun_rows[0]["actor"], rerun_rows[0]["request_id"]) == (
        f"rerun-{slug}", f"req-rerun-{slug}")
    replay = client.post(rerun_path, json={}, headers={
        **_headers(f"rerun-{slug}", f"req-rerun2-{slug}"), "Idempotency-Key": f"rerun-{slug}",
    })
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["run"]["run_id"] == new_id
    assert len([r for r in _audits(engine, "RUN_RERUN") if r["resource_id"] == new_id]) == 1


@pytest.mark.parametrize("slug", ["v1"])
def test_manual_schedule_replay_records_one_audit_and_event(client, slug):
    engine = client.app.state.engine
    publish(client, _schedule_task("audit_sched"))
    sid = _create_schedule(client, task_id="audit_sched")["schedule_id"]
    path = f"/api/v1/schedules/{sid}/run"
    key = f"manual-{slug}"
    first = client.post(path, json={}, headers={
        **_headers("bob", f"req-sched-{slug}"), "Idempotency-Key": key,
    })
    assert first.status_code == 201, first.text
    run_id = first.json()["data"]["run"]["run_id"]
    replay = client.post(path, json={}, headers={
        **_headers("bob", f"req-sched2-{slug}"), "Idempotency-Key": key,
    })
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["run"]["run_id"] == run_id
    rows = [r for r in _audits(engine, "SCHEDULE_RUN") if r["resource_id"] == run_id]
    assert len(rows) == 1
    assert (rows[0]["actor"], rows[0]["request_id"], rows[0]["resource_type"]) == (
        "bob", f"req-sched-{slug}", "run")
    with engine.db.read() as conn:
        assert conn.scalar(text(
            "SELECT count(*) FROM execution_events WHERE run_id=:r AND event_type='SCHEDULE_MANUAL_RUN'"
        ), {"r": run_id}) == 1
        assert conn.scalar(text("SELECT count(*) FROM runs WHERE trigger_ref=:s"), {"s": sid}) == 1

    conflict = client.post(path, json={"input": {"label": "changed"}}, headers={
        **_headers("bob", f"req-sched3-{slug}"), "Idempotency-Key": key,
    })
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM runs WHERE trigger_ref=:s"), {"s": sid}) == 1
    assert len([r for r in _audits(engine, "SCHEDULE_RUN") if r["resource_id"] == run_id]) == 1


def test_cancel_and_batch_cancel_audit_only_successful_transitions(client):
    from app.runtime import QUEUE_PAUSED, set_flag
    engine = client.app.state.engine
    publish(client, simple_log_task("audit_cancel"))
    set_flag(engine.db, QUEUE_PAUSED, True)
    try:
        first = client.post(
            "/api/v1/tasks/audit_cancel/versions/1.0.0/run", json={},
            headers=_headers("carol", "req-c1"),
        )
        second = client.post(
            "/tasks/audit_cancel/versions/1.0.0/run", json={},
            headers=_headers("carol", "req-c2"),
        )
        rid1 = first.json()["data"]["run"]["run_id"]
        rid2 = second.json()["data"]["run"]["run_id"]
        cancelled = client.post(f"/api/v1/runs/{rid1}/cancel", json={}, headers=_headers("carol", "req-cancel-1"))
        assert cancelled.status_code == 200, cancelled.text
        rows = [r for r in _audits(engine, "RUN_CANCEL") if r["resource_id"] == rid1]
        assert len(rows) == 1
        assert (rows[0]["actor"], rows[0]["request_id"], rows[0]["resource_type"]) == (
            "carol", "req-cancel-1", "run")
        client.post(f"/api/v1/runs/{rid1}/cancel", json={}, headers=_headers("carol", "req-cancel-2"))
        assert len([r for r in _audits(engine, "RUN_CANCEL") if r["resource_id"] == rid1]) == 1

        batch = client.post("/api/v1/runs/batch-cancel", json={"run_ids": [rid2]}, headers=_headers("dave", "req-batch"))
        assert batch.status_code == 200, batch.text
        rows = [r for r in _audits(engine, "RUN_CANCEL") if r["resource_id"] == rid2]
        assert len(rows) == 1
        assert (rows[0]["actor"], rows[0]["request_id"]) == ("dave", "req-batch")
        client.post("/api/v1/runs/batch-cancel", json={"run_ids": [rid2]}, headers=_headers("dave", "req-batch-2"))
        assert len([r for r in _audits(engine, "RUN_CANCEL") if r["resource_id"] == rid2]) == 1
    finally:
        set_flag(engine.db, QUEUE_PAUSED, False)


def test_plugin_lifecycle_audits_carry_identity(client):
    engine = client.app.state.engine
    plugin_id = TESTKIT_MANIFEST["plugin_id"]
    version = TESTKIT_MANIFEST["version"]
    upload = client.post(
        "/api/v1/plugins/upload", files={"file": ("kit.zip", kit_zip())},
        headers=_headers("erin", "req-upload"),
    )
    assert upload.status_code == 201, upload.text
    uploaded = [r for r in _audits(engine, "PLUGIN_UPLOAD") if r["resource_id"] == plugin_id]
    assert len(uploaded) == 1
    assert (uploaded[0]["actor"], uploaded[0]["request_id"], uploaded[0]["resource_type"],
            uploaded[0]["resource_version"]) == ("erin", "req-upload", "plugin", version)
    calls = [
        ("PLUGIN_ENABLE", f"/api/v1/plugins/{plugin_id}/versions/{version}/enable", "post"),
        ("PLUGIN_DISABLE", f"/api/v1/plugins/{plugin_id}/versions/{version}/disable", "post"),
        ("PLUGIN_DELETE", f"/plugins/{plugin_id}?version={version}", "delete"),
    ]
    for action, path, method in calls:
        response = getattr(client, method)(path, headers=_headers("erin", f"req-{action.lower()}"))
        assert response.status_code == 200, (action, response.text)
        rows = [r for r in _audits(engine, action) if r["resource_id"] == plugin_id]
        assert len(rows) == 1
        assert (rows[0]["actor"], rows[0]["request_id"], rows[0]["resource_type"],
                rows[0]["resource_version"]) == ("erin", f"req-{action.lower()}", "plugin", version)


def test_audit_insert_failure_rolls_back_run_and_plugin_mutations(client):
    engine = client.app.state.engine
    publish(client, simple_log_task("audit_fail"))
    before = _fresh_counts(engine.settings)
    with engine.db.transaction() as conn:
        conn.exec_driver_sql(
            "CREATE TRIGGER audit_fault BEFORE INSERT ON management_audit"
            " BEGIN SELECT raise(ABORT,'audit failure'); END"
        )
    try:
        from sqlalchemy.exc import IntegrityError
        with pytest.raises(IntegrityError):
            client.post(
                "/api/v1/tasks/audit_fail/versions/1.0.0/run", json={},
                headers=_headers("frank", "req-fail-run"),
            )
        assert _fresh_counts(engine.settings) == before

        with pytest.raises(IntegrityError):
            client.post(
                "/api/v1/plugins/upload", files={"file": ("kit.zip", kit_zip())},
                headers=_headers("frank", "req-fail-upload"),
            )
        assert _fresh_counts(engine.settings) == before
    finally:
        with engine.db.transaction() as conn:
            conn.exec_driver_sql("DROP TRIGGER IF EXISTS audit_fault")


def test_node_test_audit_failure_is_isolated(client):
    engine = client.app.state.engine
    publish(client, simple_log_task("audit_node"))
    with engine.db.transaction() as conn:
        conn.exec_driver_sql(
            "CREATE TRIGGER audit_fault BEFORE INSERT ON management_audit"
            " BEGIN SELECT raise(ABORT,'audit failure'); END"
        )
    try:
        response = client.post(
            "/api/v1/tasks/audit_node/versions/1.0.0/nodes/log1/test",
            json={"inputs": {"message": "hello"}, "allow_side_effects": False},
            headers=_headers("gina", "req-node"),
        )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["status"] == "success"
        assert _audits(engine, "TASK_NODE_TEST") == []
    finally:
        with engine.db.transaction() as conn:
            conn.exec_driver_sql("DROP TRIGGER IF EXISTS audit_fault")
