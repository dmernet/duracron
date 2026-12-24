"""Webhook Route & Response semantics tests (spec sections 9.4, 9.5, 6.4)."""
from __future__ import annotations

import time

from support import (
    create_route,
    edge,
    end_node,
    http_trigger_task,
    log_node,
    method_node,
    poll_run,
    publish,
    run_nodes,
    start_node,
    start_run,
    upload_plugin,  # noqa: F401  (kept for parity with other suites)
)


def _simple_echo_task(task_id: str = "wh_echo", **kw) -> dict:
    task = http_trigger_task(task_id, **kw)
    publish_kwargs = kw
    return task, publish_kwargs


def _webhook_task(task_id: str = "wh_task", status_code: int = 201, headers: dict | None = None,
                  body: dict | None = None, with_response: bool = True,
                  before: list | None = None, after: list | None = None,
                  trigger_types: list | None = None, input_schema: dict | None = None) -> dict:
    return http_trigger_task(
        task_id, status_code=status_code, headers=headers,
        body=body if body is not None else {
            "success": True, "data": {"echo": {"$ref": "input"}}, "error": None,
        },
        with_response=with_response, before=before, after=after,
        trigger_types=trigger_types, input_schema=input_schema,
    )


# ---------------------------------------------------------------------------
# Route management
# ---------------------------------------------------------------------------
def test_route_crud_validation_conflict_enable_disable_delete(client):
    publish(client, _webhook_task("wh_route_task"))
    r = client.post("/routes", json={
        "name": "orders", "path": "/orders/create/", "http_method": "post",
        "task_id": "wh_route_task", "task_version": "1.0.0",
        "config": {"input_mapping": {"x": "$request.body.x"}},
    })
    assert r.status_code == 201, r.text
    route = r.json()["data"]
    rid = route["route_id"]
    assert route["path"] == "orders/create"
    assert route["http_method"] == "POST"
    assert route["webhook_path"] == "/webhooks/orders/create"
    assert route["enabled"] is True
    assert route["config"] == {"input_mapping": {"x": "$request.body.x"}}

    # get + list filters
    assert client.get(f"/routes/{rid}").json()["data"]["route_id"] == rid
    lst = client.get("/routes", params={"task_id": "wh_route_task"}).json()["data"]
    assert lst["total"] == 1 and lst["items"][0]["route_id"] == rid
    assert client.get("/routes", params={"enabled": "false"}).json()["data"]["total"] == 0
    assert client.get("/routes", params={"enabled": "true"}).json()["data"]["total"] == 1

    # duplicate path+method -> 409 ROUTE_CONFLICT
    dup = client.post("/routes", json={
        "name": "dup", "path": "orders/create", "http_method": "POST",
        "task_id": "wh_route_task", "task_version": "1.0.0",
    })
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "ROUTE_CONFLICT"
    # same path different method is allowed
    create_route(client, "orders/create", "wh_route_task", method="GET")

    # validation errors
    for payload, field in [
        ({"name": "", "path": "a", "http_method": "POST", "task_id": "wh_route_task", "task_version": "1.0.0"}, "name"),
        ({"name": "n", "path": "a b", "http_method": "POST", "task_id": "wh_route_task", "task_version": "1.0.0"}, "path"),
        ({"name": "n", "path": "a/../b", "http_method": "POST", "task_id": "wh_route_task", "task_version": "1.0.0"}, "path"),
        ({"name": "n", "path": "a", "http_method": "TRACE", "task_id": "wh_route_task", "task_version": "1.0.0"}, "http_method"),
        ({"name": "n", "path": "a", "http_method": "POST", "task_id": "wh_route_task"}, "task_version"),
        ({"name": "n", "path": "a", "http_method": "POST", "task_id": "wh_route_task", "task_version": "1.0.0", "config": {"input_mapping": []}}, "config"),
    ]:
        resp = client.post("/routes", json=payload)
        assert resp.status_code == 422, (payload, resp.text)
        err = resp.json()["error"]
        assert err["code"] == "ROUTE_INVALID"
        assert any(d.get("field") == field for d in err["details"]), (field, err)
    unknown = client.post("/routes", json={
        "name": "n", "path": "a", "http_method": "POST", "task_id": "wh_route_task",
        "task_version": "1.0.0", "bogus": 1,
    })
    assert unknown.status_code == 422

    # unpublished task binding rejected
    r2 = client.post("/routes", json={
        "name": "unpub", "path": "unpub", "http_method": "POST",
        "task_id": "wh_route_task", "task_version": "9.9.9",
    })
    assert r2.status_code == 404 and r2.json()["error"]["code"] == "TASK_VERSION_NOT_FOUND"

    # update
    upd = client.put(f"/routes/{rid}", json={"name": "orders-v2", "path": "/orders/v2/", "enabled": False})
    assert upd.status_code == 200, upd.text
    assert upd.json()["data"]["path"] == "orders/v2" and upd.json()["data"]["enabled"] is False
    assert upd.json()["data"]["name"] == "orders-v2"
    assert upd.json()["data"]["webhook_path"] == "/webhooks/orders/v2"
    # update conflict with GET route on same path+method
    c2 = client.post("/routes", json={
        "name": "o", "path": "orders/v2", "http_method": "POST",
        "task_id": "wh_route_task", "task_version": "1.0.0",
    })
    assert c2.status_code == 409

    # disable/enable
    dis = client.post(f"/routes/{rid}/disable")
    assert dis.json()["data"]["enabled"] is False
    en = client.post(f"/routes/{rid}/enable")
    assert en.json()["data"]["enabled"] is True

    # delete + 404
    assert client.delete(f"/routes/{rid}").json()["data"]["deleted"] is True
    assert client.get(f"/routes/{rid}").status_code == 404
    assert client.delete(f"/routes/{rid}").status_code == 404
    assert client.put(f"/routes/{rid}", json={"name": "x"}).status_code == 404


# ---------------------------------------------------------------------------
# Webhook input construction
# ---------------------------------------------------------------------------
def test_webhook_default_input_structure(client):
    task = _webhook_task("wh_default_input", body={
        "success": True, "data": {"echo": {"$ref": "input"}}, "error": None,
    })
    publish(client, task)
    route = create_route(client, "hooks/default", "wh_default_input")
    r = client.post("/webhooks/hooks/default?x=1&y=two", json={"a": [1, 2], "b": "text"},
                    headers={"X-Custom-Header": "H1"})
    assert r.status_code == 201, r.text
    run_id = None
    # find the run via trigger_ref
    runs = client.get("/runs", params={"trigger_source": "webhook", "task_id": "wh_default_input"}).json()["data"]
    assert runs["total"] == 1
    run = runs["items"][0]
    run_id = run["run_id"]
    inp = run["input"]
    assert inp["body"] == {"a": [1, 2], "b": "text"}
    assert inp["query"] == {"x": "1", "y": "two"}
    assert inp["headers"]["x-custom-header"] == "H1"
    assert inp["path_params"] == {"route_path": "hooks/default"}
    assert inp["method"] == "POST"
    assert inp["path"] == "/webhooks/hooks/default"
    assert inp["route"] == {"route_id": route["route_id"]}
    assert r.json()["data"]["echo"]["body"] == {"a": [1, 2], "b": "text"}
    finished = poll_run(client, run_id)
    assert finished["status"] == "success"
    assert finished["trigger_ref"] == route["route_id"]


def test_webhook_input_mapping_resolves_request_values(client):
    task = _webhook_task("wh_mapped", input_schema={
        "type": "object", "required": ["order_id", "token"],
        "properties": {"order_id": {"type": "string"}, "token": {"type": "string"}},
    })
    publish(client, task)
    route = create_route(client, "hooks/mapped", "wh_mapped", config={"input_mapping": {
        "order_id": "$request.body.id",
        "token": "$request.headers.x-token",
        "q": "$request.query.q",
        "method": "$request.method",
        "path": "$request.path",
        "route_id": "$request.route.route_id",
        "nested": {"raw": "$request.body.meta", "missing": "$request.body.nope"},
        "literal": 7,
    }})
    r = client.post("/webhooks/hooks/mapped?q=hello",
                    json={"id": "ORD-1", "meta": {"k": "v"}},
                    headers={"X-Token": "secret"})
    assert r.status_code == 201, r.text
    echoed = r.json()["data"]["echo"]
    assert echoed["order_id"] == "ORD-1"
    assert echoed["token"] == "secret"
    assert echoed["q"] == "hello"
    assert echoed["method"] == "POST"
    assert echoed["path"] == "/webhooks/hooks/mapped"
    assert echoed["route_id"] == route["route_id"]
    assert echoed["nested"] == {"raw": {"k": "v"}, "missing": None}
    assert echoed["literal"] == 7


# ---------------------------------------------------------------------------
# Response node & default responses
# ---------------------------------------------------------------------------
def test_response_node_returns_early_and_run_continues_in_background(client):
    task = _webhook_task(
        "wh_early", status_code=201,
        headers={"Content-Type": "application/json", "X-Order": "created"},
        body={"success": True, "data": {"order": {"$ref": "input.body.id"}}, "error": None},
        after=[method_node("wait", "core.delay", inputs={"seconds": 0.6}), log_node("audit", "done")],
    )
    publish(client, task)
    create_route(client, "orders/early", "wh_early")
    started = time.time()
    r = client.post("/webhooks/orders/early", json={"id": "A-1"})
    elapsed = time.time() - started
    assert r.status_code == 201
    assert r.headers.get("x-order") == "created"
    assert r.json() == {"success": True, "data": {"order": "A-1"}, "error": None}
    assert elapsed < 0.45, f"response node should return before background work finishes ({elapsed:.2f}s)"

    runs = client.get("/runs", params={"task_id": "wh_early"}).json()["data"]
    assert runs["total"] == 1
    rid = runs["items"][0]["run_id"]
    mid = client.get(f"/runs/{rid}").json()["data"]
    assert mid["response_committed"] is True
    assert mid["response_source"] == "response_node"
    run = poll_run(client, rid)
    assert run["status"] == "success", run
    assert run["response_status_code"] == 201
    assert run["response_source"] == "response_node"
    assert run["response_body"] == {"success": True, "data": {"order": "A-1"}, "error": None}
    nodes = run_nodes(client, rid)
    assert nodes["respond"]["status"] == "success"
    assert nodes["wait"]["status"] == "success"
    assert nodes["audit"]["status"] == "success"


def test_default_success_response_when_task_has_no_response_node(client):
    task = _webhook_task("wh_no_response", with_response=False, after=[log_node("audit")])
    publish(client, task)
    create_route(client, "hooks/noresp", "wh_no_response")
    r = client.post("/webhooks/hooks/noresp", json={"k": 1})
    assert r.status_code == 200, r.text
    assert r.json() == {"success": True, "data": {}, "error": None}
    runs = client.get("/runs", params={"task_id": "wh_no_response"}).json()["data"]
    rid = runs["items"][0]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "success"
    # default response is committed only when the run reaches a terminal state
    assert run["response_source"] == "default_success"
    assert run["response_status_code"] == 200


def test_default_error_response_when_run_fails(client):
    fail_node = method_node("boom", "core.json_transform", inputs={
        "data": {"present": 1}, "extract": "missing", "strict": True,
    })
    task = _webhook_task("wh_fail", with_response=False, after=[fail_node])
    publish(client, task)
    create_route(client, "hooks/fail", "wh_fail")
    r = client.post("/webhooks/hooks/fail", json={})
    assert r.status_code == 500, r.text
    body = r.json()
    assert body["success"] is False
    assert body["error"]["code"] == "RUN_FAILED"
    runs = client.get("/runs", params={"task_id": "wh_fail"}).json()["data"]
    run = poll_run(client, runs["items"][0]["run_id"])
    assert run["status"] == "failed"
    assert run["response_source"] == "default_error"
    assert run["response_status_code"] == 500


def test_second_response_node_fails_with_response_already_committed(client):
    task = {
        "task_id": "wh_two_response", "name": "two resp", "version": "1.0.0",
        "entry_node_id": "start", "trigger_types": ["api", "webhook"],
        "nodes": [
            start_node(),
            {"node_id": "r1", "node_type": "response", "config": {
                "status_code": 200, "headers": {"Content-Type": "application/json"},
                "body": {"first": True},
            }},
            {"node_id": "r2", "node_type": "response", "config": {
                "status_code": 201, "headers": {"Content-Type": "application/json"},
                "body": {"second": True},
            }},
            end_node(),
        ],
        "edges": [edge("start", "r1"), edge("r1", "r2"), edge("r2", "end")],
    }
    publish(client, task)
    create_route(client, "hooks/two", "wh_two_response")
    r = client.post("/webhooks/hooks/two", json={})
    assert r.status_code == 200 and r.json() == {"first": True}
    runs = client.get("/runs", params={"task_id": "wh_two_response"}).json()["data"]
    rid = runs["items"][0]["run_id"]
    run = poll_run(client, rid)
    assert run["status"] == "failed"
    assert run["error"]["code"] == "RESPONSE_ALREADY_COMMITTED"
    nodes = run_nodes(client, rid)
    assert nodes["r1"]["status"] == "success"
    assert nodes["r2"]["status"] == "failed"
    assert nodes["r2"]["error"]["code"] == "RESPONSE_ALREADY_COMMITTED"
    # committed response stays the first one
    assert run["response_source"] == "response_node"
    assert run["response_status_code"] == 200
    assert run["response_body"] == {"first": True}


def test_response_timeout_default_and_late_response_node_skipped(settings_factory, tmp_path):
    from fastapi.testclient import TestClient
    from app.engine import Engine
    from app.main import create_app

    settings = settings_factory(response_timeout_seconds=0.35)
    engine = Engine(settings)
    app = create_app(settings=settings, engine=engine)
    with TestClient(app) as client:
        task = _webhook_task(
            "wh_timeout",
            before=[method_node("wait", "core.delay", inputs={"seconds": 0.7})],
        )
        publish(client, task)
        create_route(client, "hooks/timeout", "wh_timeout")
        started = time.time()
        r = client.post("/webhooks/hooks/timeout", json={"x": 1})
        elapsed = time.time() - started
        assert r.status_code == 504, r.text
        assert 0.3 <= elapsed < 1.5, elapsed
        body = r.json()
        assert body["success"] is False and body["error"]["code"] == "RESPONSE_TIMEOUT"

        runs = client.get("/runs", params={"task_id": "wh_timeout"}).json()["data"]
        rid = runs["items"][0]["run_id"]
        run = poll_run(client, rid)
        assert run["status"] == "success", run
        assert run["response_source"] == "default_timeout"
        assert run["response_status_code"] == 504
        nodes = run_nodes(client, rid)
        assert nodes["wait"]["status"] == "success"
        assert nodes["respond"]["status"] == "skipped"
        assert nodes["respond"]["error"]["code"] == "HTTP_RESPONSE_ALREADY_SENT"


def test_response_node_on_non_http_trigger_fails_run(api):
    client = api.client
    task = _webhook_task("wh_sched_trigger", trigger_types=["api", "schedule"])
    publish(client, task)
    result = api.engine.run_service.create_run_from_task(
        "wh_sched_trigger", "1.0.0", {}, trigger_source="schedule", trigger_ref="sch_test",
    )
    run = poll_run(client, result["run"]["run_id"])
    assert run["status"] == "failed"
    assert run["error"]["code"] == "RESPONSE_NODE_REQUIRES_HTTP_TRIGGER"
    nodes = run_nodes(client, run["run_id"])
    assert nodes["respond"]["status"] == "failed"
    assert nodes["respond"]["error"]["code"] == "RESPONSE_NODE_REQUIRES_HTTP_TRIGGER"
    # no HTTP response is committed for non-webhook triggers
    assert run["response_committed"] is False


# ---------------------------------------------------------------------------
# Webhook routing edge cases & idempotency
# ---------------------------------------------------------------------------
def test_webhook_unknown_disabled_and_bad_requests(client):
    task = _webhook_task("wh_route_edge")
    publish(client, task)
    route = create_route(client, "hooks/edge", "wh_route_edge")

    assert client.post("/webhooks/hooks/unknown", json={}).status_code == 404
    r = client.get("/webhooks/hooks/edge")  # registered as POST only
    assert r.status_code == 404 and r.json()["error"]["code"] == "ROUTE_NOT_FOUND"

    # invalid JSON body on a matched route -> 400
    bad = client.post("/webhooks/hooks/edge", content=b"{not-json", headers={"Content-Type": "application/json"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_REQUEST"

    # disabled route -> 404
    client.post(f"/routes/{route['route_id']}/disable")
    dis = client.post("/webhooks/hooks/edge", json={})
    assert dis.status_code == 404 and dis.json()["error"]["code"] == "ROUTE_NOT_FOUND"
    client.post(f"/routes/{route['route_id']}/enable")
    assert client.post("/webhooks/hooks/edge", json={}).status_code == 201


def test_webhook_idempotency_key_replay_conflict_and_no_dedupe_without_key(client):
    task = _webhook_task("wh_idem")
    publish(client, task)
    create_route(client, "hooks/idem", "wh_idem")

    r1 = client.post("/webhooks/hooks/idem", json={"n": 1}, headers={"Idempotency-Key": "k-1"})
    assert r1.status_code == 201, r1.text
    first = r1.json()
    r2 = client.post("/webhooks/hooks/idem", json={"n": 1}, headers={"Idempotency-Key": "k-1"})
    assert r2.status_code == 201
    assert r2.json() == first
    runs = client.get("/runs", params={"task_id": "wh_idem"}).json()["data"]
    assert runs["total"] == 1
    poll_run(client, runs["items"][0]["run_id"])

    # same key, different body -> 409 IDEMPOTENCY_CONFLICT
    conflict = client.post("/webhooks/hooks/idem", json={"n": 2}, headers={"Idempotency-Key": "k-1"})
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # no key -> new run every time
    assert client.post("/webhooks/hooks/idem", json={"n": 1}).status_code == 201
    assert client.post("/webhooks/hooks/idem", json={"n": 1}).status_code == 201
    runs = client.get("/runs", params={"task_id": "wh_idem"}).json()["data"]
    assert runs["total"] == 3

    # different key -> distinct run
    r3 = client.post("/webhooks/hooks/idem", json={"n": 1}, headers={"Idempotency-Key": "k-2"})
    assert r3.status_code == 201
    assert client.get("/runs", params={"task_id": "wh_idem"}).json()["data"]["total"] == 4
