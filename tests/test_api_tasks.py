"""API envelope, Task versioning, pagination, auth and OpenAPI tests."""
from __future__ import annotations

import json
import os

import pytest

from support import (
    EXAMPLES_DIR,
    create_route,
    edge,
    end_node,
    event_types,
    http_trigger_task,
    log_node,
    poll_run,
    publish,
    run_nodes,
    simple_log_task,
    start_node,
    start_run,
)


def test_healthz_and_readyz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True and body["error"] is None
    assert body["data"]["status"] == "ok"
    assert body["data"]["service"] == "duracron"

    r = client.get("/readyz")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["status"] == "ready"
    assert data["checks"] == {"database": True, "plugin_dir": True, "workers": True, "started": True}


def test_openapi_document_contains_all_api_groups(client):
    r = client.get("/openapi.json")
    assert r.status_code == 200
    doc = r.json()
    assert doc["info"]["title"] == "DuraCron"
    paths = set(doc["paths"].keys())
    for expected in [
        "/tasks", "/tasks/validate", "/tasks/import", "/tasks/{task_id}",
        "/tasks/{task_id}/versions/{version}", "/tasks/{task_id}/versions/{version}/publish",
        "/tasks/{task_id}/versions/{version}/deprecate", "/tasks/{task_id}/versions/{version}/run",
        "/tasks/{task_id}/versions/{version}/export",
        "/runs", "/runs/{run_id}", "/runs/{run_id}/nodes", "/runs/{run_id}/cancel", "/runs/{run_id}/resume",
        "/methods", "/methods/{method_id}", "/methods/{method_id}/versions", "/methods/{method_id}/versions/{version}",
        "/plugins/upload", "/plugins", "/plugins/{plugin_id}", "/plugins/{plugin_id}/versions/{version}",
        "/routes", "/routes/{route_id}", "/schedules", "/schedules/{schedule_id}",
        "/webhooks/{route_path}", "/healthz", "/readyz",
    ]:
        if not expected.startswith(("/webhooks", "/healthz", "/readyz")):
            expected = "/api/v1" + expected
        assert expected in paths, f"missing OpenAPI path {expected}"


def test_unknown_route_returns_unified_error_envelope(client):
    r = client.get("/does-not-exist")
    assert r.status_code == 404
    body = r.json()
    assert body == {
        "success": False,
        "data": None,
        "error": {"code": "NOT_FOUND", "message": body["error"]["message"], "details": body["error"]["details"]},
    }


def test_invalid_json_body_is_rejected_with_unified_error(client):
    # /tasks reports structural validation failures as TASK_VALIDATION_ERROR (422)
    r = client.post("/tasks", content=b"{not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    assert r.json()["success"] is False
    assert r.json()["error"]["code"] == "TASK_VALIDATION_ERROR"
    # other endpoints report a generic bad request (400)
    r = client.post("/routes", content=b"{not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INVALID_REQUEST"


def test_pagination_rejects_bad_parameters(client):
    for params in ({"page": 0}, {"page": "x"}, {"page_size": 0}, {"page_size": 100000}):
        r = client.get("/tasks", params=params)
        assert r.status_code == 400, params
        assert r.json()["error"]["code"] == "INVALID_REQUEST"


def test_pagination_shape_and_total(client):
    for i in range(5):
        task = simple_log_task(task_id=f"pg_task_{i}")
        assert client.post("/tasks", json=task).status_code == 201
    r = client.get("/tasks", params={"page": 2, "page_size": 2})
    data = r.json()["data"]
    assert set(data.keys()) == {"total", "page", "page_size", "items"}
    assert data["total"] == 5 and data["page"] == 2 and data["page_size"] == 2
    assert len(data["items"]) == 2


def test_auth_token_protects_management_apis_but_not_webhooks(settings_factory):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory(admin_token="s3cret-token")
    engine = Engine(settings)
    app = create_app(settings=settings, engine=engine)
    with TestClient(app) as client:
        for method, path in [("get", "/tasks"), ("get", "/runs"), ("get", "/methods"), ("get", "/plugins"),
                             ("get", "/routes"), ("get", "/schedules")]:
            r = getattr(client, method)(path)
            assert r.status_code == 401, path
            assert r.json()["error"]["code"] == "UNAUTHORIZED"
            r = getattr(client, method)(path, headers={"Authorization": "Bearer wrong"})
            assert r.status_code == 401
            r = getattr(client, method)(path, headers={"Authorization": "Basic s3cret-token"})
            assert r.status_code == 401
            r = getattr(client, method)(path, headers={"Authorization": "Bearer s3cret-token"})
            assert r.status_code == 200, path
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 200
        # webhook endpoint never asks for the admin token; unknown route is 404
        r = client.get("/webhooks/unknown/path")
        assert r.status_code == 404
        assert r.json()["error"]["code"] == "ROUTE_NOT_FOUND"


def test_task_version_lifecycle(client):
    task = simple_log_task("lifecycle")
    r = client.post("/tasks", json=task)
    assert r.status_code == 201
    d = r.json()["data"]
    assert d["task_id"] == "lifecycle" and d["version"] == "1.0.0" and d["status"] == "draft"
    assert d["definition_hash"].startswith("sha256:")
    assert d["published_at"] is None

    # duplicate create -> 409
    r = client.post("/tasks", json=task)
    assert r.status_code == 409 and r.json()["error"]["code"] == "TASK_VERSION_EXISTS"

    # second draft version of the same task is allowed
    task2 = simple_log_task("lifecycle", version="1.1.0")
    assert client.post("/tasks", json=task2).status_code == 201

    # update draft
    task["name"] = "Updated name"
    r = client.put("/tasks/lifecycle/versions/1.0.0", json=task)
    assert r.status_code == 200 and r.json()["data"]["definition"]["name"] == "Updated name"

    # path / body mismatch
    r = client.put("/tasks/lifecycle/versions/1.0.0", json=task2)
    assert r.status_code == 422 and r.json()["error"]["code"] == "TASK_VALIDATION_ERROR"

    # publish
    r = client.post("/tasks/lifecycle/versions/1.0.0/publish")
    assert r.status_code == 200
    pub = r.json()["data"]
    assert pub["status"] == "published" and pub["published_at"] is not None

    # published version is immutable: update / delete / publish again
    r = client.put("/tasks/lifecycle/versions/1.0.0", json=task)
    assert r.status_code == 409 and r.json()["error"]["code"] == "TASK_VERSION_IMMUTABLE"
    r = client.delete("/tasks/lifecycle/versions/1.0.0")
    assert r.status_code == 409 and r.json()["error"]["code"] == "TASK_VERSION_IMMUTABLE"
    r = client.post("/tasks/lifecycle/versions/1.0.0/publish")
    assert r.status_code == 409 and r.json()["error"]["code"] == "TASK_VERSION_IMMUTABLE"

    # task details list both versions
    r = client.get("/tasks/lifecycle")
    assert r.status_code == 200
    versions = {v["version"]: v for v in r.json()["data"]["versions"]}
    assert set(versions) == {"1.0.0", "1.1.0"}
    assert versions["1.0.0"]["status"] == "published" and versions["1.1.0"]["status"] == "draft"

    # delete the draft; task stays because the published version remains
    r = client.delete("/tasks/lifecycle/versions/1.1.0")
    assert r.status_code == 200 and r.json()["data"]["deleted"] is True
    r = client.get("/tasks/lifecycle")
    assert [v["version"] for v in r.json()["data"]["versions"]] == ["1.0.0"]

    # export returns exactly the stored definition
    r = client.get("/tasks/lifecycle/versions/1.0.0/export")
    assert r.status_code == 200 and r.json()["data"] == task

    # deprecate is idempotent; draft cannot be deprecated
    r = client.post("/tasks/lifecycle/versions/1.0.0/deprecate")
    assert r.status_code == 200 and r.json()["data"]["status"] == "deprecated"
    assert r.json()["data"]["deprecated_at"] is not None
    r = client.post("/tasks/lifecycle/versions/1.0.0/deprecate")
    assert r.status_code == 200 and r.json()["data"]["status"] == "deprecated"

    # import creates a new draft version
    task3 = simple_log_task("imported_task")
    r = client.post("/tasks/import", json=task3)
    assert r.status_code == 201 and r.json()["data"]["status"] == "draft"

    # unknown task / version
    assert client.get("/tasks/nope").status_code == 404
    assert client.get("/tasks/nope/versions/1.0.0").status_code == 404
    r = client.get("/tasks/lifecycle/versions/9.9.9")
    assert r.status_code == 404 and r.json()["error"]["code"] == "TASK_VERSION_NOT_FOUND"


def test_validate_endpoint_modes(client):
    task = simple_log_task("val_task")
    r = client.post("/tasks/validate", json=task)
    assert r.status_code == 200 and r.json()["data"] == {"valid": True, "mode": "draft", "errors": []}

    r = client.post("/tasks/validate?mode=publish", json=task)
    assert r.status_code == 200 and r.json()["data"]["valid"] is True

    # wrapper body {mode, definition} is accepted too
    r = client.post("/tasks/validate", json={"mode": "publish", "definition": task})
    assert r.status_code == 200 and r.json()["data"]["mode"] == "publish"

    bad = simple_log_task("val_bad")
    bad["nodes"] = [start_node()]  # no edges, no end -> invalid
    r = client.post("/tasks/validate", json=bad)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "TASK_VALIDATION_ERROR"
    assert isinstance(err["details"], list) and err["details"]

    r = client.post("/tasks/validate?mode=bogus", json=task)
    assert r.status_code == 422 and r.json()["error"]["code"] == "TASK_VALIDATION_ERROR"


def test_run_task_requires_published_version(client):
    task = simple_log_task("draft_run")
    client.post("/tasks", json=task)
    r = client.post("/tasks/draft_run/versions/1.0.0/run", json={"input": {}})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "TASK_VERSION_NOT_PUBLISHED"
    assert client.get("/runs").json()["data"]["total"] == 0


def test_run_trigger_type_must_be_allowed_by_task(client):
    task = simple_log_task("api_only_task")
    publish(client, task)
    r = client.post("/tasks/api_only_task/versions/1.0.0/run", json={"input": {"x": 1}})
    assert r.status_code == 201
    run = poll_run(client, r.json()["data"]["run"]["run_id"])
    assert run["status"] == "success"
    # uppercase trigger types are normalized; an api-only task cannot be used by a route
    r = client.post("/routes", json={"name": "r", "path": "api-only", "http_method": "POST",
                                     "task_id": "api_only_task", "task_version": "1.0.0"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "TRIGGER_TYPE_NOT_ALLOWED"


def test_run_api_input_schema_validation(client):
    task = simple_log_task("schema_task")
    task["input_schema"] = {
        "type": "object", "required": ["name"], "additionalProperties": False,
        "properties": {"name": {"type": "string", "minLength": 2}},
    }
    publish(client, task)
    r = client.post("/tasks/schema_task/versions/1.0.0/run", json={"input": {"name": "x"}})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "TASK_VALIDATION_ERROR"
    assert any(d.get("code") == "INPUT_SCHEMA_VIOLATION" for d in err["details"])
    r = client.post("/tasks/schema_task/versions/1.0.0/run", json={"input": {"name": "ok", "extra": 1}})
    assert r.status_code == 422
    r = client.post("/tasks/schema_task/versions/1.0.0/run", json={"input": {"name": "ok"}})
    assert r.status_code == 201
    run = poll_run(client, r.json()["data"]["run"]["run_id"])
    assert run["status"] == "success"


def test_run_accepts_bare_object_or_input_wrapper(client):
    task = simple_log_task("input_shape")
    publish(client, task)
    r1 = client.post("/tasks/input_shape/versions/1.0.0/run", json={"a": 1})
    r2 = client.post("/tasks/input_shape/versions/1.0.0/run", json={"input": {"a": 1}})
    r3 = client.post("/tasks/input_shape/versions/1.0.0/run")
    assert r1.status_code == 201 and r2.status_code == 201 and r3.status_code == 201
    assert r1.json()["data"]["run"]["input"] == {"a": 1}
    assert r2.json()["data"]["run"]["input"] == {"a": 1}
    assert r3.json()["data"]["run"]["input"] == {}
    for rr in (r1, r2, r3):
        poll_run(client, rr.json()["data"]["run"]["run_id"])


def test_api_run_idempotency(client):
    task = simple_log_task("idem_api")
    publish(client, task)
    h = {"Idempotency-Key": "api-key-1"}
    r1 = client.post("/tasks/idem_api/versions/1.0.0/run", json={"input": {"v": 1}}, headers=h)
    assert r1.status_code == 201
    assert r1.json()["data"]["duplicate"] is False
    run1 = r1.json()["data"]["run"]
    poll_run(client, run1["run_id"])

    r2 = client.post("/tasks/idem_api/versions/1.0.0/run", json={"input": {"v": 1}}, headers=h)
    assert r2.status_code == 200
    assert r2.json()["data"]["duplicate"] is True
    assert r2.json()["data"]["run"]["run_id"] == run1["run_id"]
    assert r2.json()["data"]["idempotency"]["key"] == "api-key-1"

    r3 = client.post("/tasks/idem_api/versions/1.0.0/run", json={"input": {"v": 2}}, headers=h)
    assert r3.status_code == 409
    assert r3.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # no idempotency header -> always a new run
    r4 = client.post("/tasks/idem_api/versions/1.0.0/run", json={"input": {"v": 1}})
    assert r4.status_code == 201 and r4.json()["data"]["run"]["run_id"] != run1["run_id"]


def test_api_run_idempotency_key_too_long(client):
    task = simple_log_task("idem_len")
    publish(client, task)
    r = client.post("/tasks/idem_len/versions/1.0.0/run", json={"input": {}},
                    headers={"Idempotency-Key": "k" * 256})
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_REQUEST"


def test_runs_list_filters_and_nodes_events(client):
    publish(client, simple_log_task("runs_list"))
    run_ids = []
    for i in range(3):
        d = start_run(client, "runs_list", "1.0.0", {"i": i})
        run_ids.append(d["run"]["run_id"])
        poll_run(client, run_ids[-1])

    r = client.get("/runs", params={"task_id": "runs_list", "status": "success", "page_size": 2})
    data = r.json()["data"]
    assert data["total"] == 3 and len(data["items"]) == 2
    # newest first
    assert data["items"][0]["created_at"] >= data["items"][1]["created_at"]

    r = client.get("/runs", params={"task_id": "runs_list", "status": "failed"})
    assert r.json()["data"]["total"] == 0

    r = client.get("/runs", params={"run_id": run_ids[1]})
    assert r.json()["data"]["total"] == 1 and r.json()["data"]["items"][0]["run_id"] == run_ids[1]

    rid = run_ids[0]
    nodes = run_nodes(client, rid)
    assert set(nodes) == {"start", "log1", "end"}
    assert nodes["log1"]["status"] == "success"
    assert nodes["log1"]["output"] == {"logged": True, "message": "hello", "level": "info"}
    assert nodes["log1"]["attempt"] == 1

    ev = event_types(client, rid)
    for expected in ("RUN_CREATED", "JOB_ENQUEUED", "JOB_CLAIMED", "NODE_EXECUTION_SUCCEEDED", "RUN_SUCCEEDED"):
        assert expected in ev

    run = client.get(f"/runs/{rid}").json()["data"]
    assert run["status"] == "success"
    assert run["output"] == {"logged": True, "message": "hello", "level": "info"}
    assert run["trigger_source"] == "api"
    assert run["dependency_snapshot"]["methods"] == [{
        "method_id": "core.log", "method_version": "1.0.0", "provider_type": "builtin",
        "provider_id": "core", "provider_version": "1.0.0",
    }]
    assert run["finished_at"] is not None

    assert client.get("/runs/run_missing").status_code == 404
    assert client.get("/runs/run_missing/nodes").status_code == 404
    assert client.get("/runs/run_missing/events").status_code == 404


def test_concurrent_run_limit(settings_factory):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory(max_concurrent_runs=1)
    engine = Engine(settings)
    app = create_app(settings=settings, engine=engine)
    with TestClient(app) as client:
        task = simple_log_task("limit_task")
        # slow task using delay so the first run stays active
        task["nodes"] = [
            start_node(),
            {"node_id": "slow", "node_type": "method",
             "config": {"method_id": "core.delay", "method_version": "1.0.0", "inputs": {"seconds": 0.6}}},
            end_node(),
        ]
        task["edges"] = [edge("start", "slow"), edge("slow", "end")]
        publish(client, task)
        r1 = client.post("/tasks/limit_task/versions/1.0.0/run", json={"input": {}})
        assert r1.status_code == 201
        r2 = client.post("/tasks/limit_task/versions/1.0.0/run", json={"input": {}})
        assert r2.status_code == 429
        assert r2.json()["error"]["code"] == "CONCURRENCY_LIMIT_EXCEEDED"
        poll_run(client, r1.json()["data"]["run"]["run_id"])


def test_example_tasks_validate_and_publish(client):
    """All built-in-only example tasks must pass draft + publish validation and run."""
    import glob
    files = sorted(glob.glob(os.path.join(EXAMPLES_DIR, "tasks", "*.json")))
    assert files
    order = ["subflow_child.json", "subflow_parent.json"]
    files.sort(key=lambda f: (order.index(os.path.basename(f)) if os.path.basename(f) in order else 99))
    for f in files:
        with open(f, encoding="utf-8") as fh:
            task = json.load(fh)
        r = client.post("/tasks", json=task)
        assert r.status_code == 201, f"{f}: {r.text}"
        r = client.post(f"/tasks/{task['task_id']}/versions/{task['version']}/publish")
        assert r.status_code == 200, f"{f}: {r.text}"
    # quick smoke of a few examples
    rid = start_run(client, "simple_echo", "1.0.0", {"message": "hi", "body": {"order_id": "O-9"}})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success" and run["response_committed"] is True
    assert run["response_source"] == "response_node" and run["response_status_code"] == 200
    assert run["response_body"]["data"]["echo"]["message"] == "hi"
    rid = start_run(client, "loop_items", "1.0.0", {"items": [{"value": 1}, {"value": 2}, {"value": 3}]})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success" and run["output"]["summary"]["count"] == 3
    rid = start_run(client, "if_case_routing", "1.0.0", {"amount": 120, "currency": "CNY"})["run"]["run_id"]
    assert poll_run(client, rid)["status"] == "success"
    rid = start_run(client, "parallel_fanout", "1.0.0", {"order_id": "O-1"})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success"
    assert run["output"]["branches"]["failed_branches"] == []
    rid = start_run(client, "subflow_parent", "1.0.0", {"text": "hello"})["run"]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success" and run["output"] == {"result": "hello"}
