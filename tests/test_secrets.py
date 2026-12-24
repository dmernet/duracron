"""Tests for document 06: secrets and sensitive data protection."""
from __future__ import annotations

import json

from tests.support import kit_zip, method_node, simple_log_task, upload_plugin, poll_run


def _create_secret(client, name, value="s3cr3t-value", expect=201):
    r = client.post("/api/v1/secrets", json={"name": name, "value": value})
    assert r.status_code == expect, r.text
    return r.json().get("data") or r.json()


def test_secret_crud_is_write_only(client):
    data = _create_secret(client, "api_key")
    assert data["name"] == "api_key"
    assert data["revision"] == 1
    assert "value" not in data
    # list returns metadata only
    r = client.get("/api/v1/secrets")
    items = r.json()["data"]["items"]
    assert any(i["name"] == "api_key" for i in items)
    assert all("value" not in i for i in items)
    # get returns metadata only
    r = client.get("/api/v1/secrets/api_key")
    assert r.json()["data"]["name"] == "api_key"
    assert "value" not in r.json()["data"]
    # update increments revision
    r = client.put("/api/v1/secrets/api_key", json={"value": "new-value"})
    assert r.status_code == 200
    assert r.json()["data"]["revision"] == 2
    # delete
    r = client.delete("/api/v1/secrets/api_key")
    assert r.status_code == 200
    assert r.json()["data"]["deleted"] is True
    assert client.get("/api/v1/secrets/api_key").status_code == 404


def test_secret_duplicate_and_invalid(client):
    _create_secret(client, "dup")
    r = client.post("/api/v1/secrets", json={"name": "dup", "value": "x"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "SECRET_CONFLICT"
    r = client.post("/api/v1/secrets", json={"name": "bad name!", "value": "x"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "SECRET_INVALID"
    r = client.post("/api/v1/secrets", json={"name": "ok", "value": ""})
    assert r.status_code == 422


def test_secret_reference_forbidden_in_non_method_location(client):
    task = simple_log_task("forbidden_secret")
    # put $secret in the response node (non-method) -> forbidden
    task["nodes"] = [
        {"node_id": "start", "node_type": "start", "config": {}},
        method_node("m1", "core.log", "1.0.0", {"message": "hi"}),
        {"node_id": "end", "node_type": "end", "config": {"output_mapping": {"x": {"$secret": "leak"}}}},
    ]
    task["edges"] = [
        {"source": "start", "target": "m1"}, {"source": "m1", "target": "end"},
    ]
    r = client.post("/tasks", json=task)
    assert r.status_code == 422
    codes = {e["code"] for e in r.json()["error"]["details"]}
    assert "SECRET_REF_FORBIDDEN" in codes


def test_missing_secret_fails_publish(client):
    _create_secret(client, "existing")
    task = simple_log_task("missing_secret")
    task["nodes"] = [
        {"node_id": "start", "node_type": "start", "config": {}},
        method_node("m1", "core.log", "1.0.0", {"message": {"$secret": "nope_does_not_exist"}}),
        {"node_id": "end", "node_type": "end", "config": {}},
    ]
    task["edges"] = [{"source": "start", "target": "m1"}, {"source": "m1", "target": "end"}]
    # draft create succeeds (no existence check), publish fails
    r = client.post("/tasks", json=task)
    assert r.status_code == 201, r.text
    r = client.post("/tasks/missing_secret/versions/1.0.0/publish")
    assert r.status_code == 422
    codes = {e["code"] for e in r.json()["error"]["details"]}
    assert "SECRET_NOT_FOUND" in codes


def test_secret_resolution_and_redaction(api):
    client, engine = api.client, api.engine
    upload_plugin(client, kit_zip())
    r = client.post("/plugins/testkit/versions/1.0.0/enable")
    assert r.status_code == 200, r.text
    _create_secret(client, "mysecret", value="super-secret-value-123")
    task = {
        "task_id": "secret_echo", "name": "Secret Echo", "version": "1.0.0",
        "entry_node_id": "start", "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            method_node("echo1", "testkit.echo", "1.0.0", {"secret": {"$secret": "mysecret"}}),
            {"node_id": "end", "node_type": "end", "config": {}},
        ],
        "edges": [{"source": "start", "target": "echo1"}, {"source": "echo1", "target": "end"}],
    }
    r = client.post("/tasks", json=task)
    assert r.status_code == 201, r.text
    r = client.post("/tasks/secret_echo/versions/1.0.0/publish")
    assert r.status_code == 200, r.text
    r = client.post("/tasks/secret_echo/versions/1.0.0/run", json={"input": {}})
    assert r.status_code == 201, r.text
    run_id = r.json()["data"]["run"]["run_id"]
    run = poll_run(client, run_id)
    assert run["status"] == "success"
    # node output must have the resolved secret redacted to "***"
    r = client.get(f"/runs/{run_id}/nodes", params={"page_size": 500})
    node = next(n for n in r.json()["data"]["items"] if n["node_id"] == "echo1")
    assert node["output"]["echo"]["secret"] == "***"
    # secret_refs_json records (name, revision) metadata only
    with engine.db.read() as conn:
        from sqlalchemy import text
        row = conn.execute(text("SELECT secret_refs_json FROM node_executions WHERE node_id='echo1'")).fetchone()
    refs = json.loads(row._mapping["secret_refs_json"])
    assert refs == [{"name": "mysecret", "revision": 1}]
