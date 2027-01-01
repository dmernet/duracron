"""Tests for document 11: run operations (rerun, batch cancel, node test, etc.)."""
from __future__ import annotations

from tests.support import simple_log_task, poll_run, publish


def test_rerun_creates_fresh_run(client):
    task = simple_log_task("rerun_task")
    publish(client, task)
    r = client.post("/tasks/rerun_task/versions/1.0.0/run", json={"input": {"x": 1}})
    rid = r.json()["data"]["run"]["run_id"]
    assert poll_run(client, rid)["status"] == "success"
    r = client.post(f"/api/v1/runs/{rid}/rerun", json={})
    assert r.status_code == 201
    new_rid = r.json()["data"]["run"]["run_id"]
    assert new_rid != rid
    run = poll_run(client, new_rid)
    assert run["status"] == "success"
    assert run.get("rerun_of") == rid
    assert run.get("run_kind") == "production"


def test_rerun_non_rerunnable_409(client):
    task = simple_log_task("rerun_bad")
    publish(client, task)
    r = client.post("/tasks/rerun_bad/versions/1.0.0/run", json={"input": {}})
    rid = r.json()["data"]["run"]["run_id"]
    # run is still active -> 409
    resp = client.post(f"/api/v1/runs/{rid}/rerun", json={})
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "RUN_NOT_RERUNNABLE"
    assert client.post(f"/api/v1/runs/nope/rerun", json={}).status_code == 404


def test_batch_cancel(client):
    task = simple_log_task("batch_cancel_task")
    # block so runs stay active and cancellable
    task["nodes"][1]["config"] = {"method_id": "core.delay", "method_version": "1.0.0",
                                  "inputs": {"seconds": 30}}
    publish(client, task)
    ids = []
    for i in range(3):
        r = client.post("/tasks/batch_cancel_task/versions/1.0.0/run", json={"input": {}})
        ids.append(r.json()["data"]["run"]["run_id"])
    r = client.post("/api/v1/runs/batch-cancel", json={"run_ids": ids})
    assert r.status_code == 200
    results = r.json()["data"]["results"]
    assert len(results) == 3
    assert all(x["success"] for x in results)
    # invalid body
    assert client.post("/api/v1/runs/batch-cancel", json={"run_ids": []}).status_code == 400
    assert client.post("/api/v1/runs/batch-cancel", json={"run_ids": ["a", "a"]}).status_code == 400


def test_cron_preview(client):
    r = client.post("/api/v1/cron/preview", json={"cron_expression": "*/5 * * * *", "count": 3})
    assert r.status_code == 200
    data = r.json()["data"]
    assert len(data["next_fire_times"]) == 3
    assert data["truncated"] is False
    # invalid cron
    r = client.post("/api/v1/cron/preview", json={"cron_expression": "not a cron"})
    assert r.status_code == 422


def test_run_kind_filter(client):
    task = simple_log_task("kind_task")
    publish(client, task)
    r = client.post("/tasks/kind_task/versions/1.0.0/run", json={"input": {}})
    rid = r.json()["data"]["run"]["run_id"]
    assert poll_run(client, rid)["status"] == "success"
    # production default
    r = client.get("/api/v1/runs")
    assert any(i["run_id"] == rid for i in r.json()["data"]["items"])
    # run_kind field present
    assert r.json()["data"]["items"][0]["run_kind"] == "production"


def test_node_test(api):
    client, engine = api.client, api.engine
    task = simple_log_task("node_test_task")
    publish(client, task)
    r = client.post("/api/v1/tasks/node_test_task/versions/1.0.0/nodes/log1/test", json={})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["status"] == "success"
    assert data["output"]["logged"] is True
    # unknown node -> 404
    assert client.post("/api/v1/tasks/node_test_task/versions/1.0.0/nodes/nope/test", json={}).status_code == 404


def test_node_test_dc1_expressions(client):
    inputs = {
        "message": "${string.toUpperCase(input.name) + ':' + array.join(input.items, ',')}",
        "data": {"first": "${input.items[0]}", "total": "${array.sum(input.nums)}"},
    }
    task = simple_log_task(
        "node_dc1",
        settings={"expression_language": "dc1", "expression_timezone": "UTC"},
    )
    task["nodes"][1]["config"]["inputs"] = inputs
    publish(client, task)
    url = "/api/v1/tasks/node_dc1/versions/1.0.0/nodes/log1/test"
    r = client.post(url, json={
        "inputs": inputs,
        "context": {"input": {"name": "alice", "items": ["a", "b"], "nums": [1, 2, 3]}},
    })
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["status"] == "success", data
    assert data["output"]["message"] == "ALICE:a,b"
    r = client.post(url, json={
        "inputs": {"message": "${string.trim(input.text)}"},
        "context": {"input": {"text": "  spaced  "}},
    })
    assert r.status_code == 200, r.text
    assert r.json()["data"]["output"]["message"] == "spaced"
    r = client.post(url, json={"inputs": inputs, "context": {}})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["status"] == "failed" and data["error"]["code"] == "CONTEXT_REF_NOT_FOUND"
