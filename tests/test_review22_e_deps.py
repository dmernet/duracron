"""22E.2 dependency identity, usage queries and function lifecycle (G09/A3/P4/P5)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest
from sqlalchemy import event, text

from app.core.utils import now_ts
from support import kit_files, upload_plugin, zip_bytes


def _plugin_zip(version: str = "1.0.0", plugin_id: str = "testkit") -> bytes:
    files = kit_files(plugin_id=plugin_id, version=version, top="pkg")
    manifest = json.loads(files["manifest.json"])
    for method in manifest["methods"]:
        method["version"] = version
        method["method_id"] = f"{plugin_id}.{method['method_id'].split('.', 1)[1]}"
    files["manifest.json"] = json.dumps(manifest)
    return zip_bytes(files, top="pkg")


def _method_task(task_id: str, version: str, plugin_id: str = "testkit") -> dict:
    return {
        "task_id": task_id, "name": task_id, "version": version,
        "entry_node_id": "start", "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            {"node_id": "call", "node_type": "method",
             "config": {"method_id": f"{plugin_id}.echo", "method_version": version, "inputs": {}}},
            {"node_id": "end", "node_type": "end", "config": {}},
        ],
        "edges": [
            {"source": "start", "target": "call"}, {"source": "call", "target": "end"},
        ],
    }


def _insert_run(engine, run_id, snapshot_raw, *, status="interrupted"):
    with engine.db.transaction() as conn:
        conn.execute(
            text(
                "INSERT INTO runs (run_id, task_id, task_version, definition_hash, trigger_source,"
                " status, subflow_depth, dependency_snapshot_json, response_committed,"
                " cancel_requested, created_at, updated_at, version, run_kind)"
                " VALUES (:rid, 'pin_task', '1.0.0', 'hash', 'api', :status, 0, :snap,"
                " 0, 0, :now, :now, 1, 'production')"
            ),
            {"rid": run_id, "snap": snapshot_raw, "status": status, "now": now_ts()},
        )


def _clone_versions(engine, task_id: str, version: str, count: int):
    with engine.db.transaction() as conn:
        base = conn.execute(
            text("SELECT * FROM task_versions WHERE task_id=:t AND version=:v"),
            {"t": task_id, "v": version},
        ).mappings().one()
        deps = conn.execute(
            text("SELECT * FROM task_version_dependencies WHERE task_version_id=:id"),
            {"id": base["id"]},
        ).mappings().all()
        now = now_ts()
        for index in range(count):
            tid = f"{task_id}_{index:03d}"
            vid = f"tver_clone_{index:03d}"
            conn.execute(
                text("INSERT INTO tasks (task_id, name, description, created_at, updated_at)"
                     " VALUES (:tid, :tid, '', :now, :now)"),
                {"tid": tid, "now": now},
            )
            conn.execute(
                text("INSERT INTO task_versions (id, task_id, version, status, definition_json,"
                     " definition_hash, created_at, updated_at, published_at, revision)"
                     " VALUES (:vid, :tid, :ver, 'published', :def, :hash, :now, :now, :now, 1)"),
                {"vid": vid, "tid": tid, "ver": version, "def": base["definition_json"],
                 "hash": base["definition_hash"], "now": now},
            )
            for dep in deps:
                conn.execute(
                    text("INSERT INTO task_version_dependencies (id, task_version_id, method_id,"
                         " method_version, provider_type, provider_id, provider_version)"
                         " VALUES (:id, :vid, :mid, :mver, :pt, :pid, :pver)"),
                    {"id": f"dep_clone_{index}_{dep['id']}", "vid": vid,
                     "mid": dep["method_id"], "mver": dep["method_version"],
                     "pt": dep["provider_type"], "pid": dep["provider_id"],
                     "pver": dep["provider_version"]},
                )
            conn.execute(
                text("INSERT INTO routes (route_id, name, path, http_method, task_id, task_version,"
                     " enabled, config_json, created_at, updated_at, revision)"
                     " VALUES (:rid, 'r', :path, 'POST', :tid, :ver, 0, '{}', :now, :now, 1)"),
                {"rid": f"rte_clone_{index:03d}", "path": f"/clone/{index:03d}",
                 "tid": tid, "ver": version, "now": now},
            )
            conn.execute(
                text("INSERT INTO schedules (schedule_id, name, cron_expression, timezone, task_id,"
                     " task_version, input_json, enabled, misfire_policy, overlap_policy,"
                     " created_at, updated_at, revision)"
                     " VALUES (:sid, 's', '0 * * * *', 'UTC', :tid, :ver, '{}', 0, 'skip',"
                     " 'skip', :now, :now, 1)"),
                {"sid": f"sch_clone_{index:03d}", "tid": tid, "ver": version, "now": now},
            )


def test_usage_uses_structured_pins_for_compact_and_spaced_snapshots(client):
    engine = client.app.state.engine
    assert upload_plugin(client, _plugin_zip()).status_code == 201
    assert client.post("/plugins/testkit/versions/1.0.0/enable").status_code == 200
    task = _method_task("pin_task", "1.0.0")
    assert client.post("/tasks", json=task).status_code == 201
    assert client.post("/tasks/pin_task/versions/1.0.0/publish").status_code == 200

    pin = {"method_id": "testkit.echo", "method_version": "1.0.0",
           "provider_type": "plugin", "provider_id": "testkit", "provider_version": "1.0.0"}
    fpins = [{"function_id": "testkit.fn", "version": "1.0.0", "provider_type": "plugin",
              "provider_id": "testkit", "provider_version": "1.0.0"}]
    snapshot = {"methods": [pin, pin], "functions": [fpins[0], fpins[0]]}
    _insert_run(engine, "run_compact", json.dumps(snapshot, separators=(",", ":")))
    _insert_run(engine, "run_spaced", json.dumps(snapshot, indent=2))
    _insert_run(engine, "run_other_provider", json.dumps({
        "methods": [{**pin, "provider_id": "testkit2"}],
    }))
    _insert_run(engine, "run_other_version", json.dumps({
        "methods": [{**pin, "provider_version": "2.0.0"}],
    }))

    data = client.get("/api/v1/plugins/testkit/versions/1.0.0/usages").json()["data"]
    assert data["active_runs"] == 2  # one per Run even with duplicate method+function pins
    assert [t["task_id"] for t in data["task_versions"]] == ["pin_task"]

    # Protection uses the same structured matcher.
    response = client.post("/plugins/testkit/versions/1.0.0/uninstall")
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "PLUGIN_DEPENDENCY_ACTIVE_RUN"
    run_ids = response.json()["error"]["details"][0]["run_ids"]
    assert sorted(run_ids) == ["run_compact", "run_spaced"]


def test_corrupt_snapshot_reports_diagnostic_and_blocks_removal(client):
    engine = client.app.state.engine
    assert upload_plugin(client, _plugin_zip()).status_code == 201
    assert client.post("/plugins/testkit/versions/1.0.0/enable").status_code == 200
    _insert_run(engine, "run_corrupt", "{not-json")
    usages = client.get("/api/v1/plugins/testkit/versions/1.0.0/usages")
    assert usages.status_code == 409, usages.text
    error = usages.json()["error"]
    assert error["code"] == "INVALID_STATE"
    assert error["details"][0]["run_id"] == "run_corrupt"

    uninstall = client.post("/plugins/testkit/versions/1.0.0/uninstall")
    assert uninstall.status_code == 409
    assert uninstall.json()["error"]["code"] == "INVALID_STATE"
    delete = client.delete("/plugins/testkit/versions/1.0.0")
    assert delete.status_code == 409
    assert delete.json()["error"]["details"][0]["run_id"] == "run_corrupt"

    # Missing pin fields are corrupt too, never treated as zero usage.
    with engine.db.transaction() as conn:
        conn.execute(
            text("UPDATE runs SET dependency_snapshot_json=:s WHERE run_id='run_corrupt'"),
            {"s": json.dumps({"methods": [{"method_id": "testkit.echo"}]})},
        )
    again = client.get("/api/v1/plugins/testkit/versions/1.0.0/usages")
    assert again.status_code == 409
    assert again.json()["error"]["details"][0]["reason"] == "pin_fields_missing"


def test_plugin_usage_query_count_is_constant_for_1_and_100_versions(settings_factory):
    from app.engine import Engine

    engine = Engine(settings_factory())
    assert engine.plugin_manager.upload_plugin(_plugin_zip())["status"] == "uploaded"
    assert engine.plugin_manager.enable_plugin("testkit", "1.0.0")["status"] == "enabled"
    engine.task_service.create_task(_method_task("usage_base", "1.0.0"))
    engine.task_service.publish("usage_base", "1.0.0")

    from app.introspection import plugin_version_usages

    def count_queries():
        statements = []

        def capture(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        event.listen(engine.db.engine, "before_cursor_execute", capture)
        try:
            data = plugin_version_usages(engine.db, "testkit", "1.0.0")
        finally:
            event.remove(engine.db.engine, "before_cursor_execute", capture)
        return len(statements), data

    one_count, one = count_queries()
    _clone_versions(engine, "usage_base", "1.0.0", 99)
    many_count, many = count_queries()
    assert many_count == one_count
    assert len(one["task_versions"]) == 1
    assert len(many["task_versions"]) == 100
    assert len(many["routes"]) == 99 and len(many["schedules"]) == 99
    assert [t["task_id"] for t in many["task_versions"]] == sorted(
        t["task_id"] for t in many["task_versions"])
    # A task with two matching methods from one provider still appears once.
    assert len({(r["task_id"], r["task_version"]) for r in many["routes"]}) == 99


def test_published_only_method_usage_does_not_decode_drafts(client, monkeypatch):
    import app.introspection as introspection

    engine = client.app.state.engine
    task = {
        "task_id": "pub_usage", "name": "pub", "version": "1.0.0",
        "entry_node_id": "start", "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            {"node_id": "one", "node_type": "method",
             "config": {"method_id": "core.log", "method_version": "1.0.0",
                        "inputs": {"message": "a"}}},
            {"node_id": "two", "node_type": "method",
             "config": {"method_id": "core.log", "method_version": "1.0.0",
                        "inputs": {"message": "b"}}},
            {"node_id": "end", "node_type": "end", "config": {}},
        ],
        "edges": [
            {"source": "start", "target": "one"}, {"source": "one", "target": "two"},
            {"source": "two", "target": "end"},
        ],
    }
    assert client.post("/tasks", json=task).status_code == 201
    assert client.post("/tasks/pub_usage/versions/1.0.0/publish").status_code == 200
    draft = {**task, "task_id": "draft_usage", "version": "1.0.0"}
    assert client.post("/tasks", json=draft).status_code == 201

    calls = {"count": 0}
    original = introspection.json_loads

    def counting(value, default=None):
        calls["count"] += 1
        return original(value, default)

    monkeypatch.setattr(introspection, "json_loads", counting)
    published = introspection.method_version_usages(
        engine.db, engine.registry, "core.log", "1.0.0", status_filter="published",
        page=1, page_size=1,
    )
    assert calls["count"] == 0
    assert published["total"] == 1 and published["items"][0]["task_id"] == "pub_usage"

    everything = introspection.method_version_usages(
        engine.db, engine.registry, "core.log", "1.0.0", page=1, page_size=10,
    )
    assert calls["count"] >= 1
    assert [item["task_id"] for item in everything["items"]] == ["draft_usage", "pub_usage"]
    assert all(item["status"] == "draft" for item in everything["items"] if item["task_id"] == "draft_usage")

    filtered = introspection.method_version_usages(
        engine.db, engine.registry, "core.log", "1.0.0", status_filter="draft",
        task_id="draft_usage", page=1, page_size=10,
    )
    assert filtered["total"] == 1 and filtered["items"][0]["task_id"] == "draft_usage"


def _function_plugin_zip(version: str = "1.0.0") -> bytes:
    manifest = {
        "manifest_version": 2,
        "name": "Report tools",
        "plugin_id": "reports",
        "version": version,
        "engine_api_version": "^1.0",
        "functions": [{
            "function_id": "reports.normalize",
            "version": version,
            "entrypoint": "functions:normalize",
            "parameters": [{"name": "value", "schema": {"type": "string"}}],
            "errors": [], "examples": [{"args": ["ok"], "result": "ok"}],
            "return_schema": {"type": "string"},
        }],
    }
    return zip_bytes({
        "manifest.json": json.dumps(manifest),
        "__init__.py": "",
        "functions.py": "def normalize(value):\n    return value.strip().upper()\n",
    }, top="reports_plugin")


def _function_task(task_id: str, version: str = "1.0.0") -> dict:
    task = json.loads((Path(__file__).parents[1] / "docs/examples/dc1-loop.json").read_text())
    task["task_id"] = task_id
    task["version"] = version
    task["nodes"][-1]["config"]["output_mapping"]["id"] = "${reports.normalize(input.label)}"
    return task


def test_function_only_provider_restart_lifecycle(settings_factory):
    from app.engine import Engine

    settings = settings_factory()
    engine = Engine(settings)
    uploaded = engine.plugin_manager.upload_plugin(_function_plugin_zip(), actor="fn")
    assert uploaded["status"] == "uploaded"
    assert engine.plugin_manager.enable_plugin("reports", "1.0.0")["status"] == "enabled"

    task = _function_task("fn_task")
    engine.task_service.create_task(task)
    engine.task_service.publish("fn_task", "1.0.0")
    run = engine.run_service.create_run_from_task("fn_task", "1.0.0", {"count": 1, "label": " hi "})
    run_id = run["run"]["run_id"]

    # The snapshot contains a function-only plugin pin (no methods).
    with engine.db.read() as conn:
        snapshot = json.loads(conn.scalar(
            text("SELECT dependency_snapshot_json FROM runs WHERE run_id=:r"), {"r": run_id}
        ))
    assert snapshot["methods"] == []
    assert [f["function_id"] for f in snapshot["functions"] if f["provider_id"] == "reports"] == [
        "reports.normalize"
    ]
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE runs SET status='interrupted' WHERE run_id=:r"), {"r": run_id})

    # Usage/protection see the function-only pin.
    from app.introspection import plugin_version_usages
    data = plugin_version_usages(engine.db, "reports", "1.0.0")
    assert data["active_runs"] == 1
    assert [t["task_id"] for t in data["task_versions"]] == ["fn_task"]

    # Publish then disable; cold restart still provides the frozen function.
    engine.plugin_manager.disable_plugin("reports", "1.0.0")
    engine.db.dispose()
    restarted = Engine(settings)
    assert restarted.backend._provider_error(run_id) is None
    from app.dependencies import active_provider_runs
    with restarted.db.read() as conn:
        assert active_provider_runs(conn, "plugin", "reports", "1.0.0") == [run_id]
    try:
        restarted.plugin_manager.uninstall_plugin("reports", "1.0.0")
        raise AssertionError("uninstall should be blocked by function-only pin")
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", None) == "PLUGIN_DEPENDENCY_ACTIVE_RUN"
    # Out-of-band loss of files makes the recovery path report unavailable.
    with restarted.db.transaction() as conn:
        conn.execute(text("UPDATE runs SET status='running' WHERE run_id=:r"), {"r": run_id})
    install = Path(restarted.plugin_manager.resolve_install_path("reports", "1.0.0"))
    restarted.plugin_backend.unload(
        __import__("app.plugins.backend", fromlist=["PluginKey"]).PluginKey("reports", "1.0.0")
    )
    shutil.rmtree(install)
    assert restarted.backend._provider_error(run_id) is not None
    recovered = restarted.backend.recover_run(run_id)
    assert recovered["status"] == "interrupted"
    assert recovered["error"]["code"] == "FROZEN_PROVIDER_UNAVAILABLE"

    # Once no active Run remains, published function references still block deletion.
    with restarted.db.transaction() as conn:
        conn.execute(text("UPDATE runs SET status='success' WHERE run_id=:r"), {"r": run_id})
    try:
        restarted.plugin_manager.delete_plugin_version("reports", "1.0.0")
        raise AssertionError("delete should be blocked by published task reference")
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", None) == "PLUGIN_DEPENDENCY_TASK_REF"
        assert exc.details[0]["kind"] == "function"
        assert exc.details[0]["identifier"] == "reports.normalize"
