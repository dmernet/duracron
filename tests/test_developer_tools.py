"""End-to-end checks through the optional management router."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.support import simple_log_task, publish, start_run, poll_run, create_route

BASE = "/api/v1/developer-tools"


def sample(name):
    return json.loads((Path(__file__).resolve().parent / "fixtures/tasks" / (name + ".json")).read_text())


def post(client, path, **body):
    r = client.post(BASE + "/" + path, json=body)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_disabled(settings_factory):
    with TestClient(create_app(settings_factory(developer_tools=False))) as c:
        assert not c.get("/api/v1/meta").json()["data"]["features"]["developer_tools"]
        assert c.get(BASE + "/functions").status_code == 404
        assert c.get("/api/v1/functions").status_code == 200
        publish(c, simple_log_task())
        rid = start_run(c, "test_log")["run"]["run_id"]
        assert poll_run(c, rid)["status"] == "success"


def test_catalog(client):
    result = client.get(BASE + "/functions?q=string.trim").json()["data"]
    assert any(x["function_id"] == "string.trim" and x["preview_supported"] for x in result["items"])


def test_preview_scope_and_clock(client):
    ctx = {"nodes": {"a": {"output": {"value": "  x "}}}, "run": {"id": "demo"}}
    args = dict(context=ctx, instant="2026-12-31T16:03:00Z", timezone="Asia/Shanghai")
    data = post(client, "preview", expression="string.trim(nodes.a.output.value) + run.id", **args)
    assert data["value"] == "xdemo" and data["executed"] is False
    data = post(client, "preview", expression="${now().format('YYYY-MM-DD')}", **args)
    assert data["value"] == "2027-01-01"
    data = post(client, "preview", template={"a": {"$ref": "run.id"}}, schema={"type": "integer"}, **args)
    assert data["value"] == {"a": "demo"} and not data["matches_schema"]


@pytest.mark.parametrize("body", [
    {"context": {"_dc1": {}}, "expression": "1"},
    {"expression": "input.missing"}, {"expression": "string.trim("},
    {"expression": "notInstalled.unknown()"}, {"template": {"$ref": "_dc1"}},
    {"expression": "1", "instant": "2026-01-01"}, {"expression": "1", "timezone": "invalid"},
    {"expression": "1", "execute": True}, {"definition": {}, "node_id": "x"},
])
def test_rejected(client, body):
    r = client.post(BASE + "/preview", json=body)
    assert 400 <= r.status_code < 500 and r.json()["error"]["code"]


def test_inspect(client):
    def refs(name, node):
        result = post(client, "inspect", definition=sample(name), node_id=node)
        return {x["path"]: x["availability"] for x in result["references"]}
    assert refs("if_case_routing", "manual_review")["input.amount"] == "always"
    assert "loop.item" in refs("loop_items", "transform_item")
    assert "nodes.transform_item.output" not in refs("loop_items", "summarize")
    assert "nodes.bill_order.output" not in refs("parallel_fanout", "collect")
    assert "nodes.bill_order.output" not in refs("parallel_fanout", "notify_user")


def test_branch_and_loop(client):
    args = dict(definition=sample("if_case_routing"), context={"input": {"amount": 30}})
    assert post(client, "preview", node_id="check_amount", **args)["value"]["port"] == "false"
    assert post(client, "preview", node_id="review_bucket", **args)["value"]["port"] == "small"
    data = post(client, "preview", definition=sample("loop_items"), node_id="each_item",
                context={"input": {"items": [0, False, None]}})
    assert data["value"]["first"]["item"] == 0 and data["value"]["count"] == 3


def test_unsaved_and_validation(client):
    task = simple_log_task(settings={"expression_language": "dc1"})
    task["nodes"][1]["config"]["inputs"] = {"message": "${string.trim(input.name) + run.id}"}
    args = dict(definition=task, node_id="log1", context={"input": {"name": " Hi "}, "run": {"id": "!"}})
    assert post(client, "validate", definition=task)["valid"]
    assert post(client, "preview", **args)["value"] == {"message": "Hi!"}
    assert client.post(BASE + "/node-test", json=args).status_code == 400
    data = post(client, "node-test", execute=True, **args)
    assert data["output"]["message"] == "Hi!"
    for path in ("/runs", "/tasks"):
        assert client.get(path).json()["data"]["total"] == 0
    invalid = post(client, "validate", definition={})
    assert not invalid["valid"] and invalid["errors"][0]["hint"]


def test_history_and_impact(client):
    task = simple_log_task(trigger_types=["api", "webhook"])
    publish(client, task)
    create_route(client, "/developer-tools-check", "test_log")
    rid = start_run(client, "test_log", input_data={"a": 1})["run"]["run_id"]
    assert poll_run(client, rid)["status"] == "success"
    base = BASE + "/runs/" + rid
    result = client.get(base + "/diagnostics").json()["data"]
    assert not result["active_nodes"] and result["status"] == "success"
    node = next(n for n in client.get("/runs/" + rid + "/nodes").json()["data"]["items"] if n["node_id"] == "log1")
    data = client.get(base + "/context", params={"execution_id": node["execution_id"]}).json()["data"]
    assert data["context"]["input"] == {"a": 1}
    assert set(data["context"]["nodes"]) == {"start"}
    assert client.get(base + "/context?execution_id=missing").status_code == 404
    assert post(client, "node-test", execute=True, task_id="test_log", version="1.0.0",
                node_id="log1", context=data["context"])["status"] == "success"
    task["version"] = "1.0.1"
    task["description"] = "new"
    assert client.post("/tasks", json=task).status_code == 201
    result = client.get(BASE + "/tasks/test_log/versions/1.0.1/impact?against=1.0.0").json()["data"]
    assert result["diff"]["summary"]["fields_changed"] == 1
    assert result["bindings"][0]["matches_target"] is False


def test_loop_context_retains_correct_item(client):
    publish(client, sample("loop_items"))
    rid = start_run(client, "loop_items", input_data={"items": [{"value": 12}, {"value": 23}]})["run"]["run_id"]
    assert poll_run(client, rid)["status"] == "success"
    rows = client.get(f"/runs/{rid}/nodes").json()["data"]["items"]
    iterations = [r for r in rows if r["node_id"] == "transform_item"]
    assert len(iterations) == 2
    for row in iterations:
        data = client.get(BASE + f"/runs/{rid}/context", params={"execution_id": row["execution_id"]}).json()["data"]
        ctx = data["context"]
        assert set(ctx["nodes"]) == {"start"}
        assert ctx["loop"]["item"]["value"] == row["output"]["value"]
        assert ctx["loop"]["index"] == row["output"]["position"]


def test_waiting_diagnostics(client):
    from tests.support import method_node
    task = simple_log_task()
    task["nodes"][1] = method_node("log1", "core.delay", "1.1.0", {"seconds": 30})
    publish(client, task)
    rid = start_run(client, "test_log")["run"]["run_id"]
    poll_run(client, rid, statuses={"waiting"})
    data = client.get(BASE + f"/runs/{rid}/diagnostics").json()["data"]
    assert data["waiting_reason"] == "delay"
    assert data["waiting_for"][0]["deadline_at"]
    assert data["active_nodes"][0]["node_id"] == "log1"


def test_side_effect_and_explicit_test(client):
    from tests.support import method_node
    task = simple_log_task()
    task["nodes"][1] = method_node("log1", "core.db_execute", inputs={"sql": "SELECT 1"})
    body = {"definition": task, "node_id": "log1"}
    assert post(client, "preview", **body)["executed"] is False
    result = client.post(BASE + "/node-test", json={**body, "execute": True})
    assert result.json()["error"]["code"] == "TEST_RUN_SIDE_EFFECT_FORBIDDEN"
    assert client.get("/tasks").json()["data"]["total"] == 0


@pytest.mark.parametrize("mode,count,expected", [("while", 0, False), ("while", 2, True), ("do_while", 0, True)])
def test_conditional_loop(client, mode, count, expected):
    task = json.loads((Path(__file__).parents[1] / "docs/examples/dc1-loop.json").read_text())
    task["nodes"][1]["config"]["mode"] = mode
    data = post(client, "preview", definition=task, node_id="repeat", context={"input": {"count": count}})
    assert data["value"]["enter"] is expected
    assert data["timezone"] == "Asia/Shanghai"


def test_new_routes_use_existing_management_auth(settings_factory):
    with TestClient(create_app(settings_factory(admin_token="local-test-key"))) as c:
        assert c.get(BASE + "/functions").status_code == 401
        assert c.post(BASE + "/node-test", json={}).status_code == 401
        assert c.get(BASE + "/functions", headers={"Authorization": "Bearer local-test-key"}).status_code == 200


def test_nested_references_and_subflow_impact(client):
    task = sample("subflow_parent")
    assert client.post("/tasks", json=task).status_code == 201
    assert client.post("/tasks", json=sample("subflow_child")).status_code == 201
    data = client.get(BASE + "/tasks/subflow_child/versions/1.0.0/impact").json()["data"]
    assert any(row["kind"] == "subflow" and row["node_id"] == "call_child" for row in data["bindings"])
    info = post(client, "inspect", definition=task, node_id="on_success")
    assert "nodes.call_child.output" in info["used_references"]
    data = post(client, "preview", expression='string.trim(input["first-name"]) + run.id',
                context={"input": {"first-name": " Ann "}, "run": {"id": "1"}})
    assert data["used_references"] == ['input["first-name"]', "run.id"]


def test_clock_and_validation_errors(client):
    task = simple_log_task(settings={"expression_language": "dc1", "expression_clock": "scheduled"},
                           trigger_types=["schedule"])
    assert client.post(BASE + "/preview", json={"definition": task, "node_id": "log1"}).status_code == 400
    task["nodes"][1]["config"]["inputs"]["message"] = "${string.trim(}"
    invalid = post(client, "validate", definition=task)
    issue = invalid["errors"][0]
    assert issue["node_id"] == "log1" and "message" in issue["field"] and issue["hint"]


def test_schedule_impact_and_contract(client):
    task = simple_log_task(trigger_types=["schedule"])
    publish(client, task)
    r = client.post("/schedules", json={"name": "demo", "cron_expression": "* * * * *",
                    "timezone": "UTC", "task_id": "test_log", "task_version": "1.0.0",
                    "enabled": False, "input": {}})
    assert r.status_code == 201, r.text
    impact = client.get(BASE + "/tasks/test_log/versions/1.0.0/impact").json()["data"]
    assert impact["bindings"][0]["kind"] == "schedule"
    assert impact["bindings"][0]["matches_target"]
    assert not impact["bindings"][0]["enabled"]
    paths = client.get("/openapi.json").json()["paths"]
    assert len([p for p in paths if p.startswith(BASE)]) == 8
    assert "requestBody" in paths[BASE + "/preview"]["post"]


def test_env(monkeypatch):
    from app.core.config import Settings
    monkeypatch.setenv("ENGINE_DEVELOPER_TOOLS", "false")
    assert Settings.from_env().developer_tools is False
