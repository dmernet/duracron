"""Tests for document 09: dependency introspection, version diff, usage queries."""
from __future__ import annotations

from tests.support import simple_log_task


def _create_version(client, task_id, version, description=None):
    task = simple_log_task(task_id, version)
    if description:
        task["description"] = description
    r = client.post("/tasks", json=task)
    assert r.status_code == 201, r.text
    return task


def test_version_diff_deterministic(client):
    _create_version(client, "diff_task", "1.0.0")
    task2 = simple_log_task("diff_task", "2.0.0")
    task2["description"] = "changed"
    task2["nodes"].append({"node_id": "extra", "node_type": "method",
                           "config": {"method_id": "core.log", "method_version": "1.0.0", "inputs": {"message": "x"}}})
    task2["edges"] = [{"source": "start", "target": "log1"}, {"source": "log1", "target": "extra"},
                      {"source": "extra", "target": "end"}]
    assert client.post("/tasks", json=task2).status_code == 201
    r = client.get("/api/v1/tasks/diff_task/versions/1.0.0/diff", params={"against": "2.0.0"})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["from_version"] == "1.0.0"
    assert data["to_version"] == "2.0.0"
    paths = {c["path"] for c in data["changes"]}
    assert "/nodes/extra" in paths
    assert "/description" in paths
    assert data["summary"]["nodes_added"] == 1
    assert data["summary"]["fields_changed"] == 1
    # missing against -> 400
    assert client.get("/api/v1/tasks/diff_task/versions/1.0.0/diff").status_code == 400
    # missing version -> 404
    assert client.get("/api/v1/tasks/diff_task/versions/9.9.9/diff", params={"against": "1.0.0"}).status_code == 404


def test_dependencies_persisted_vs_live(client):
    task = simple_log_task("dep_task")
    assert client.post("/tasks", json=task).status_code == 201
    r = client.get("/api/v1/tasks/dep_task/versions/1.0.0/dependencies")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["persisted"] is False  # draft -> live resolution
    assert any(i["method_id"] == "core.log" for i in data["items"])
    # publish then re-check
    assert client.post("/tasks/dep_task/versions/1.0.0/publish").status_code == 200
    r = client.get("/api/v1/tasks/dep_task/versions/1.0.0/dependencies")
    assert r.json()["data"]["persisted"] is True


def test_method_usages(client):
    task = simple_log_task("usage_task")
    assert client.post("/tasks", json=task).status_code == 201
    assert client.post("/tasks/usage_task/versions/1.0.0/publish").status_code == 200
    r = client.get("/api/v1/methods/core.log/versions/1.0.0/usages")
    assert r.status_code == 200
    items = r.json()["data"]["items"]
    assert any(i["task_id"] == "usage_task" for i in items)
    # unknown method -> 404
    r = client.get("/api/v1/methods/nope.m/versions/1.0.0/usages")
    assert r.status_code == 404


def test_plugin_usages_unknown_404(client):
    r = client.get("/api/v1/plugins/nope/versions/1.0.0/usages")
    assert r.status_code == 404
