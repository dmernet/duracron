"""Tests for document 17: core method expansion (script, file, primitive methods)."""
from __future__ import annotations

from tests.support import method_node, publish


def _task_for_method(task_id, method_id, version, inputs):
    return {
        "task_id": task_id, "name": task_id, "version": "1.0.0", "entry_node_id": "start",
        "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            method_node("m1", method_id, version, inputs),
            {"node_id": "end", "node_type": "end", "config": {}},
        ],
        "edges": [{"source": "start", "target": "m1"}, {"source": "m1", "target": "end"}],
    }


def _node_test(client, task_id, method_id, version, inputs):
    task = _task_for_method(task_id, method_id, version, inputs)
    publish(client, task)
    return client.post(f"/api/v1/tasks/{task_id}/versions/1.0.0/nodes/m1/test", json={}).json()["data"]


def test_json_schema_validate(client):
    data = _node_test(client, "jsv", "core.json_schema_validate", "1.0.0",
                      {"schema": {"type": "object", "required": ["name"],
                                  "properties": {"name": {"type": "string"}}},
                       "value": {"name": "ok"}})
    assert data["status"] == "success"
    assert data["output"]["valid"] is True
    data = _node_test(client, "jsv2", "core.json_schema_validate", "1.0.0",
                      {"schema": {"type": "object", "required": ["name"]}, "value": {}})
    assert data["output"]["valid"] is False


def test_template_render(client):
    data = _node_test(client, "tpl", "core.template_render", "1.0.0",
                      {"template": "Hello {{ name }}!", "data": {"name": "world"}})
    assert data["status"] == "success"
    assert data["output"]["text"] == "Hello world!"


def test_base64(client):
    data = _node_test(client, "b64e", "core.base64", "1.0.0", {"operation": "encode", "value": "hello"})
    assert data["output"]["value"] == "aGVsbG8="
    data = _node_test(client, "b64d", "core.base64", "1.0.0", {"operation": "decode", "value": "aGVsbG8="})
    assert data["output"]["value"] == "hello"


def test_hash(client):
    import hashlib
    data = _node_test(client, "hash1", "core.hash", "1.0.0", {"algorithm": "sha256", "value": "abc"})
    assert data["output"]["digest"] == hashlib.sha256(b"abc").hexdigest()


def test_hmac_sign(client):
    import hashlib, hmac
    data = _node_test(client, "hmac1", "core.hmac_sign", "1.0.0",
                      {"algorithm": "hmac-sha256", "value": "hello", "secret_key": "key"})
    expected = hmac.new(b"key", b"hello", hashlib.sha256).hexdigest()
    assert data["output"]["signature"] == expected


def test_script_methods_disabled_by_default(client):
    r = client.get("/api/v1/methods/core.python_eval/versions/1.0.0")
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "disabled"


def test_file_write_and_read(api):
    client, engine = api.client, api.engine
    task = _task_for_method("fwrite", "core.file_write", "1.0.0", {
        "path": "out.txt", "content": "hello file",
    })
    publish(client, task)
    r = client.post("/api/v1/tasks/fwrite/versions/1.0.0/nodes/m1/test", json={})
    assert r.json()["data"]["status"] == "success"
    assert r.json()["data"]["output"]["size_bytes"] == len(b"hello file")
