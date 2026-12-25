"""22E.3 ordinary bundle decisions, races and atomicity (G16/A4/P1)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import text

from app.core.errors import EngineError
from support import upload_plugin, zip_bytes


def _bundle(version="1.0.0", *, name="Bundle Hello", cron="*/5 * * * *",
            resources=("tasks", "routes", "schedules"), extra_tasks=None) -> bytes:
    method_id = "bundlepkg.noop"
    manifest = {
        "plugin_id": "bundlepkg",
        "name": "Bundle Package",
        "version": version,
        "description": "test bundle",
        "engine_api_version": "^1.0",
        "entrypoint": "__init__.py",
        "methods": [{
            "method_id": method_id, "name": "noop", "version": version,
            "entrypoint": "methods.echo:echo",
            "input_schema": {"type": "object"}, "output_schema": {"type": "object"},
            "timeout": 10, "retry_policy": {"max_attempts": 1, "delay_seconds": 0},
            "idempotency": "none", "side_effect": False,
        }],
        "resources": {},
    }
    task = {
        "task_id": "bundlepkg.hello", "name": name, "version": "1.0.0",
        "entry_node_id": "start", "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            {"node_id": "call", "node_type": "method",
             "config": {"method_id": method_id, "method_version": version, "inputs": {}}},
            {"node_id": "end", "node_type": "end", "config": {}},
        ],
        "edges": [{"source": "start", "target": "call"}, {"source": "call", "target": "end"}],
    }
    route = {
        "key": "hello-route", "name": f"Hello Route {name}", "path": "bundlepkg/hello",
        "http_method": "POST", "task_id": "bundlepkg.hello", "task_version": "1.0.0",
        "config": {"marker": name},
    }
    schedule = {
        "key": "hello-sched", "name": f"Hello Sched {name}", "cron_expression": cron,
        "timezone": "UTC", "task_id": "bundlepkg.hello", "task_version": "1.0.0",
        "input": {"marker": name}, "misfire_policy": "skip", "overlap_policy": "skip",
    }
    files = {
        "manifest.json": "",
        "__init__.py": '"""bundlepkg"""\n',
        "methods/__init__.py": "",
        "methods/echo.py": 'def echo(context, inputs):\n    return {"ok": True}\n',
    }
    if "tasks" in resources:
        manifest["resources"]["tasks"] = ["resources/tasks/hello.json"]
        files["resources/tasks/hello.json"] = json.dumps(task)
    if "routes" in resources:
        manifest["resources"]["routes"] = ["resources/routes/hello.json"]
        files["resources/routes/hello.json"] = json.dumps(route)
    if "schedules" in resources:
        manifest["resources"]["schedules"] = ["resources/schedules/hello.json"]
        files["resources/schedules/hello.json"] = json.dumps(schedule)
    files["manifest.json"] = json.dumps(manifest)
    return zip_bytes(files, top="bundlepkg_plugin")


def _upload(client, version="1.0.0", **kwargs):
    response = upload_plugin(client, _bundle(version, **kwargs))
    assert response.status_code == 201, response.text
    return response.json()["data"]


def _url(version="1.0.0", action="preview"):
    return f"/api/v1/plugins/bundlepkg/versions/{version}/resources/{action}"


def _rows(engine):
    with engine.db.read() as conn:
        task = conn.execute(text(
            "SELECT * FROM task_versions WHERE task_id='bundlepkg.hello' AND version='1.0.0'"
        )).mappings().first()
        route = conn.execute(text(
            "SELECT * FROM routes WHERE bundle_plugin_id='bundlepkg' AND bundle_resource_key='hello-route'"
        )).mappings().first()
        schedule = conn.execute(text(
            "SELECT * FROM schedules WHERE bundle_plugin_id='bundlepkg' AND bundle_resource_key='hello-sched'"
        )).mappings().first()
        return (dict(task) if task else None, dict(route) if route else None,
                dict(schedule) if schedule else None)


def _counts(engine):
    with engine.db.read() as conn:
        return {
            "imports": conn.scalar(text("SELECT count(*) FROM bundle_imports")),
            "audits": conn.scalar(
                text("SELECT count(*) FROM management_audit WHERE action='BUNDLE_IMPORT'")
            ),
        }


def test_create_skip_update_metadata_refresh_and_repeat_import(client):
    engine = client.app.state.engine
    _upload(client)
    preview = client.post(_url(), json={})
    assert preview.status_code == 200, preview.text
    body = preview.json()["data"]
    assert body["summary"]["create"] == 3
    headers = {"X-Actor-Id": "alice", "X-Request-Id": "req-import-1"}
    applied = client.post(_url(action="apply"), json={}, headers=headers)
    assert applied.status_code == 201, applied.text
    items = applied.json()["data"]["items"]
    assert [i["kind"] for i in items] == ["task", "route", "schedule"]
    assert all(i["resource_id"] for i in items)
    task, route, sched = _rows(engine)
    assert task["status"] == "draft" and task["revision"] == 1
    assert (task["created_by"], task["updated_by"]) == ("alice", "alice")
    assert task["bundle_plugin_version"] == "1.0.0"
    assert route["enabled"] == 0 and route["revision"] == 1 and route["created_by"] == "alice"
    assert sched["enabled"] == 0 and sched["revision"] == 1
    assert sched["last_fire_at"] is None and sched["next_fire_at"] is None
    counts = _counts(engine)
    assert counts == {"imports": 1, "audits": 1}
    with engine.db.read() as conn:
        audit = conn.execute(text(
            "SELECT * FROM management_audit WHERE action='BUNDLE_IMPORT'"
        )).mappings().one()
    assert audit["actor"] == "alice" and audit["request_id"] == "req-import-1"
    assert json.loads(audit["detail_json"]) == body["summary"]

    # Plain skip: 200, no import/audit, no revisions or timestamps move.
    before = _rows(engine)
    skipped = client.post(_url(action="apply"), json={}, headers=headers)
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["data"]["summary"]["unchanged"] == 3
    assert _rows(engine) == before
    assert _counts(engine) == counts

    # Metadata refresh touches only owning version and source hash.
    with engine.db.transaction() as conn:
        for table in ("task_versions", "routes", "schedules"):
            conn.execute(text(
                f"UPDATE {table} SET bundle_plugin_version='0.9.0', bundle_source_hash='stale'"
                " WHERE bundle_plugin_id='bundlepkg'"
            ))
    stale_rows = _rows(engine)
    refreshed = client.post(_url(action="apply"), json={}, headers=headers)
    assert refreshed.status_code == 200, refreshed.text
    new_task, new_route, new_sched = _rows(engine)
    for old, new in zip(stale_rows, (new_task, new_route, new_sched)):
        assert old["revision"] == new["revision"] and old["updated_at"] == new["updated_at"]
        assert new["bundle_plugin_version"] == "1.0.0" and new["bundle_source_hash"] != "stale"
    assert stale_rows[0]["definition_json"] == new_task["definition_json"]
    assert _counts(engine) == counts

    # Update: v2 changes task, route and schedule content.
    _upload(client, "2.0.0", name="Bundle Two", cron="*/10 * * * *")
    preview = client.post(_url("2.0.0"), json={})
    assert preview.status_code == 200, preview.text
    assert preview.json()["data"]["summary"]["update"] == 3
    updated = client.post(_url("2.0.0", "apply"), json={}, headers=headers)
    assert updated.status_code == 201, updated.text
    task2, route2, sched2 = _rows(engine)
    assert task2["revision"] == 2 and task2["updated_by"] == "alice"
    assert json.loads(task2["definition_json"])["name"] == "Bundle Two"
    assert route2["revision"] == 2 and json.loads(route2["config_json"])["marker"] == "Bundle Two"
    assert sched2["revision"] == 2 and sched2["next_fire_at"] is None
    assert "*/10 * * * *" in sched2["cron_expression"]
    assert _counts(engine) == {"imports": 2, "audits": 2}

    # Repeating a successful import changes nothing outside ownership columns.
    repeat_before = _rows(engine)
    repeat = client.post(_url("2.0.0", "apply"), json={}, headers=headers)
    assert repeat.status_code == 200, repeat.text
    assert _rows(engine) == repeat_before
    assert _counts(engine) == {"imports": 2, "audits": 2}


def test_races_recompute_decisions_and_return_conflict_preview(client):
    engine = client.app.state.engine
    _upload(client)
    assert client.post("/plugins/bundlepkg/versions/1.0.0/enable").status_code == 200
    assert client.post(_url(action="apply"), json={}).status_code == 201
    _upload(client, "2.0.0", name="Bundle Two", cron="*/10 * * * *")

    # Publish the draft after preview: apply must recompute and refuse.
    preview = client.post(_url("2.0.0"), json={})
    assert preview.json()["data"]["summary"]["update"] == 3
    assert client.post("/tasks/bundlepkg.hello/versions/1.0.0/publish").status_code == 200
    response = client.post(_url("2.0.0", "apply"), json={})
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "BUNDLE_IMPORT_CONFLICT"
    details = error["details"]
    task_item = next(i for i in details["items"] if i["kind"] == "task")
    assert task_item["action"] == "conflict"
    assert task_item["reason"] == "RESOURCE_PUBLISHED_IMMUTABLE"
    fresh = client.post(_url("2.0.0"), json={}).json()["data"]
    assert details["items"] == fresh["items"]
    task, route, sched = _rows(engine)
    assert task["revision"] == 2 and route["revision"] == 1 and sched["revision"] == 1

    # Enable a route and locally edit the task between preview and apply.
    with engine.db.transaction() as conn:
        conn.execute(text(
            "UPDATE routes SET enabled=1 WHERE bundle_plugin_id='bundlepkg' AND bundle_resource_key='hello-route'"
        ))
        local = json.loads(task["definition_json"])
        local["description"] = "local"
        conn.execute(text(
            "UPDATE task_versions SET definition_json=:d, revision=revision+1, status='draft'"
            " WHERE task_id='bundlepkg.hello' AND version='1.0.0'"
        ), {"d": json.dumps(local)})
    response = client.post(_url("2.0.0", "apply"), json={})
    assert response.status_code == 409
    items = response.json()["error"]["details"]["items"]
    reasons = {i["kind"]: i["reason"] for i in items if i["action"] == "conflict"}
    assert reasons["route"] == "RESOURCE_ACTIVE"
    assert reasons["task"] == "RESOURCE_LOCALLY_MODIFIED"

    # Uninstalling between preview and apply aborts without writing.
    _upload(client, "3.0.0", name="Bundle Three")
    assert client.post(_url("3.0.0"), json={}).status_code == 200
    assert client.post("/plugins/bundlepkg/versions/3.0.0/uninstall").status_code == 200
    response = client.post(_url("3.0.0", "apply"), json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_STATE"


def test_prune_protection_ordering_and_failed_last_removal_rolls_back(client):
    engine = client.app.state.engine
    _upload(client)
    assert client.post(_url(action="apply"), json={}).status_code == 201
    _upload(client, "2.0.0", resources=())
    preview = client.post(_url("2.0.0"), json={"prune": False})
    assert preview.status_code == 200, preview.text
    body = preview.json()["data"]
    assert body["summary"]["orphan"] == 3
    assert all(i["action"] == "skip" and i["reason"] == "ORPHAN_NOT_PRUNED" for i in body["items"])
    counts = _counts(engine)
    no_prune = client.post(_url("2.0.0", "apply"), json={"prune": False})
    assert no_prune.status_code == 200
    assert _rows(engine)[0] is not None
    assert _counts(engine) == counts

    # Protected orphan: enabled schedule and an active draft Run on the task.
    with engine.db.transaction() as conn:
        conn.execute(text(
            "UPDATE schedules SET enabled=1 WHERE bundle_plugin_id='bundlepkg'"
        ))
        conn.execute(text(
            "INSERT INTO runs (run_id, task_id, task_version, definition_hash, trigger_source,"
            " status, subflow_depth, dependency_snapshot_json, response_committed,"
            " cancel_requested, created_at, updated_at, version, run_kind)"
            " VALUES ('run_draft_pin', 'bundlepkg.hello', '1.0.0', 'h', 'api', 'running', 0,"
            " '{}', 0, 0, 1, 1, 1, 'production')"
        ))
    protected = client.post(_url("2.0.0"), json={"prune": True}).json()["data"]
    actions = {(i["kind"], i["action"], i.get("reason")) for i in protected["items"]}
    assert ("schedule", "skip", "ORPHAN_PROTECTED") in actions
    assert ("task", "skip", "ORPHAN_PROTECTED") in actions
    assert ("route", "remove", None) in actions
    applied = client.post(_url("2.0.0", "apply"), json={"prune": True})
    assert applied.status_code == 201, applied.text
    removed = [i for i in applied.json()["data"]["items"] if i["action"] == "remove"]
    assert [i["kind"] for i in removed] == ["route"]
    assert removed[0]["resource_id"] and removed[0]["resource_id"].startswith("rte_")
    task, route, sched = _rows(engine)
    assert route is None and task is not None and sched is not None

    # Fail the last removal (task version delete) after schedule/route deletions.
    with engine.db.transaction() as conn:
        conn.execute(text("DELETE FROM runs WHERE run_id='run_draft_pin'"))
        conn.execute(text(
            "UPDATE schedules SET enabled=0 WHERE bundle_plugin_id='bundlepkg'"
        ))
        conn.execute(text(
            "CREATE TRIGGER block_last_task_delete BEFORE DELETE ON task_versions"
            " WHEN old.task_id='bundlepkg.hello' AND old.version='1.0.0'"
            " BEGIN SELECT RAISE(ABORT, 'blocked'); END"
        ))
    before = _rows(engine)
    before_counts = _counts(engine)
    service = engine.bundle_service
    with pytest.raises(Exception):
        service.apply("bundlepkg", "2.0.0", prune=True, actor="tester")
    after = _rows(engine)
    assert after == before
    assert _counts(engine) == before_counts
    with engine.db.transaction() as conn:
        conn.execute(text("DROP TRIGGER block_last_task_delete"))

    # Retrying now removes Schedules, Routes then Tasks and preserves removed IDs.
    retried = client.post(_url("2.0.0", "apply"), json={"prune": True})
    assert retried.status_code == 201, retried.text
    items = retried.json()["data"]["items"]
    assert [i["kind"] for i in items] == ["task", "schedule"]
    assert all(i["action"] == "remove" and i["resource_id"] for i in items)
    assert _rows(engine) == (None, None, None)
    with engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM tasks WHERE task_id='bundlepkg.hello'")) == 0
    assert _counts(engine) == {"imports": before_counts["imports"] + 1,
                               "audits": before_counts["audits"] + 1}


def test_single_snapshot_file_reads_duplicate_keys_and_identity_change(client, monkeypatch):
    engine = client.app.state.engine
    service = engine.bundle_service
    _upload(client)
    reads = {"count": 0}
    original_read = service._read_install_file

    def counting_read(install_path, rel):
        reads["count"] += 1
        return original_read(install_path, rel)

    monkeypatch.setattr(service, "_read_install_file", counting_read)
    loads = {"count": 0}
    original_load = service._load_resource_files

    def counting_load(plugin_id, version):
        loads["count"] += 1
        return original_load(plugin_id, version)

    monkeypatch.setattr(service, "_load_resource_files", counting_load)
    preview = client.post(_url(), json={})
    assert preview.status_code == 200
    assert reads["count"] == 3 and loads["count"] == 1
    captures = {"count": 0}

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            captures["count"] += 1

    from sqlalchemy import event
    event.listen(engine.db.engine, "before_cursor_execute", capture)
    try:
        applied = client.post(_url(action="apply"), json={})
    finally:
        event.remove(engine.db.engine, "before_cursor_execute", capture)
    assert applied.status_code == 201
    assert reads["count"] == 6 and loads["count"] == 2
    assert captures["count"] >= 1  # database validation is counted separately

    # Snapshot identity mismatch (manifest changed mid-operation) aborts.
    snapshot = original_load("bundlepkg", "1.0.0")
    with engine.db.transaction() as conn:
        row = conn.execute(text(
            "SELECT manifest_json FROM plugin_versions WHERE plugin_id='bundlepkg' AND version='1.0.0'"
        )).scalar()
        manifest = json.loads(row)
        manifest["description"] = "changed mid-flight"
        conn.execute(text(
            "UPDATE plugin_versions SET manifest_json=:m WHERE plugin_id='bundlepkg' AND version='1.0.0'"
        ), {"m": json.dumps(manifest)})
    with monkeypatch.context() as patch:
        patch.setattr(service, "_load_resource_files", lambda pid, v: snapshot)
        response = client.post(_url(), json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_STATE"

    # Duplicate resource keys inside one package are rejected before indexing.
    files = {
        "manifest.json": json.dumps({
            "plugin_id": "duppkg", "name": "dup", "version": "1.0.0",
            "engine_api_version": "^1.0", "entrypoint": "__init__.py",
            "methods": [{
                "method_id": "duppkg.m", "name": "m", "version": "1.0.0",
                "entrypoint": "methods.m:f", "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
            }],
            "resources": {"tasks": ["resources/tasks/a.json", "resources/tasks/b.json"]},
        }),
        "__init__.py": "",
        "methods/__init__.py": "",
        "methods/m.py": "def f(context, inputs):\n    return {}\n",
        "resources/tasks/a.json": json.dumps({
            "task_id": "duppkg.t", "name": "a", "version": "1.0.0",
            "entry_node_id": "start", "trigger_types": ["api"],
            "nodes": [{"node_id": "start", "node_type": "start", "config": {}},
                      {"node_id": "end", "node_type": "end", "config": {}}],
            "edges": [{"source": "start", "target": "end"}],
        }),
        "resources/tasks/b.json": json.dumps({
            "task_id": "duppkg.t", "name": "b", "version": "1.0.0",
            "entry_node_id": "start", "trigger_types": ["api"],
            "nodes": [{"node_id": "start", "node_type": "start", "config": {}},
                      {"node_id": "end", "node_type": "end", "config": {}}],
            "edges": [{"source": "start", "target": "end"}],
        }),
    }
    uploaded = upload_plugin(client, zip_bytes(files, top="duppkg_plugin"))
    assert uploaded.status_code == 201, uploaded.text
    dup_preview = client.post("/api/v1/plugins/duppkg/versions/1.0.0/resources/preview", json={})
    assert dup_preview.status_code == 409
    assert dup_preview.json()["error"]["code"] == "BUNDLE_IMPORT_CONFLICT"
    dup_apply = client.post("/api/v1/plugins/duppkg/versions/1.0.0/resources/apply", json={})
    assert dup_apply.status_code == 409
