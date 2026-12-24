"""Tests for document 16: capability bundle plugin packaging."""
from __future__ import annotations

import json

from tests.support import kit_files, upload_plugin, zip_bytes


def _bundle_zip():
    manifest = {
        "plugin_id": "bundlepkg",
        "name": "Bundle Package",
        "version": "1.0.0",
        "description": "test bundle",
        "engine_api_version": "^1.0",
        "entrypoint": "__init__.py",
        "methods": [
            {"method_id": "bundlepkg.noop", "name": "noop", "version": "1.0.0",
             "entrypoint": "methods.echo:echo", "input_schema": {"type": "object"},
             "output_schema": {"type": "object"}, "timeout": 10,
             "retry_policy": {"max_attempts": 1, "delay_seconds": 0},
             "idempotency": "none", "side_effect": False},
        ],
        "resources": {
            "tasks": ["resources/tasks/hello.json"],
        },
    }
    task = {
        "task_id": "bundlepkg.hello", "name": "Bundle Hello", "version": "1.0.0",
        "entry_node_id": "start", "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            {"node_id": "log1", "node_type": "method",
             "config": {"method_id": "bundlepkg.noop", "method_version": "1.0.0", "inputs": {}}},
            {"node_id": "end", "node_type": "end", "config": {}},
        ],
        "edges": [{"source": "start", "target": "log1"}, {"source": "log1", "target": "end"}],
    }
    files = {
        "manifest.json": json.dumps(manifest, ensure_ascii=False),
        "__init__.py": '"""bundlepkg"""\n',
        "methods/__init__.py": "",
        "methods/echo.py": 'def echo(context, inputs):\n    return {"ok": True}\n',
        "requirements.txt": "# stdlib only\n",
        "resources/tasks/hello.json": json.dumps(task, ensure_ascii=False),
    }
    return zip_bytes(files, top="bundlepkg_plugin")


def test_bundle_upload_preview_apply(client):
    data = _bundle_zip()
    r = upload_plugin(client, data)
    assert r.status_code == 201, r.text
    # declared resources
    r = client.get("/api/v1/plugins/bundlepkg/versions/1.0.0/resources")
    assert r.status_code == 200
    declared = r.json()["data"]["declared"]
    assert declared["tasks"] == ["resources/tasks/hello.json"]
    assert r.json()["data"]["counts"]["tasks"] == 1
    # preview
    r = client.post("/api/v1/plugins/bundlepkg/versions/1.0.0/resources/preview", json={})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["summary"]["create"] == 1
    assert data["items"][0]["action"] == "create"
    assert data["items"][0]["kind"] == "task"
    assert data["items"][0]["key"] == "bundlepkg.hello@1.0.0"
    # apply
    r = client.post("/api/v1/plugins/bundlepkg/versions/1.0.0/resources/apply", json={})
    assert r.status_code == 201, r.text
    # task created as draft
    r = client.get("/api/v1/tasks/bundlepkg.hello/versions/1.0.0")
    assert r.status_code == 200
    assert r.json()["data"]["status"] == "draft"
    # re-apply is a no-op (all skip)
    r = client.post("/api/v1/plugins/bundlepkg/versions/1.0.0/resources/apply", json={})
    assert r.status_code == 200
    assert r.json()["data"]["summary"]["unchanged"] == 1


def test_bundle_invalid_manifest_rejected(client):
    manifest = {
        "plugin_id": "badbundle", "name": "Bad", "version": "1.0.0",
        "engine_api_version": "^1.0", "entrypoint": "__init__.py",
        "methods": [{"method_id": "badbundle.m", "version": "1.0.0",
                     "entrypoint": "methods.m:f", "input_schema": {"type": "object"},
                     "output_schema": {"type": "object"}}],
        "resources": {"tasks": ["resources/tasks/not_a_real_file.json"]},
    }
    files = {
        "manifest.json": json.dumps(manifest),
        "__init__.py": "",
        "methods/__init__.py": "",
        "methods/m.py": "def f(c, i): return {}\n",
    }
    r = upload_plugin(client, zip_bytes(files, top="bad"))
    assert r.status_code == 422
