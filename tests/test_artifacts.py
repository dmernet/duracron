"""Tests for document 07: artifacts, large payloads, and output limits."""
from __future__ import annotations

import io

from tests.support import kit_zip, method_node, upload_plugin, poll_run


def _upload(client, content=b"hello world", name="hello.txt", ttl=None):
    files = {"file": (name, content, "text/plain")}
    data = {}
    if ttl is not None:
        data["ttl_seconds"] = ttl
    r = client.post("/api/v1/artifacts", files=files, data=data)
    assert r.status_code == 201, r.text
    return r.json()["data"]


def test_artifact_upload_list_get_content_delete(client):
    meta = _upload(client)
    assert meta["artifact_id"].startswith("art_")
    assert meta["size_bytes"] == len(b"hello world")
    assert meta["sha256"]
    # list
    r = client.get("/api/v1/artifacts")
    assert any(i["artifact_id"] == meta["artifact_id"] for i in r.json()["data"]["items"])
    # get
    r = client.get(f"/api/v1/artifacts/{meta['artifact_id']}")
    assert r.json()["data"]["artifact_id"] == meta["artifact_id"]
    # content with ETag
    r = client.get(f"/api/v1/artifacts/{meta['artifact_id']}/content")
    assert r.status_code == 200
    assert r.content == b"hello world"
    assert r.headers.get("etag") == f'"{meta["sha256"]}"'
    # delete
    r = client.delete(f"/api/v1/artifacts/{meta['artifact_id']}")
    assert r.json()["data"]["deleted"] is True
    assert client.get(f"/api/v1/artifacts/{meta['artifact_id']}").status_code == 404


def test_artifact_oversized_upload_rejected(settings_factory):
    from app.engine import Engine
    from app.main import create_app
    from fastapi.testclient import TestClient
    s = settings_factory(artifact_max_bytes=10)
    eng = Engine(s)
    app = create_app(settings=s, engine=eng)
    with TestClient(app) as c:
        r = c.post("/api/v1/artifacts", files={"file": ("big.bin", b"x" * 100, "application/octet-stream")})
        assert r.status_code == 413
        assert r.json()["error"]["code"] == "ARTIFACT_TOO_LARGE"
    eng.db.dispose()


def test_artifact_expired_returns_410(settings_factory):
    from app.engine import Engine
    from app.main import create_app
    from fastapi.testclient import TestClient
    s = settings_factory(artifact_ttl_seconds=1)
    eng = Engine(s)
    app = create_app(settings=s, engine=eng)
    with TestClient(app) as c:
        meta = c.post("/api/v1/artifacts", files={"file": ("x.txt", b"data", "text/plain")}).json()["data"]
        eng.artifact_service.sweep()
        import time
        time.sleep(1.1)
        # mark expired directly for determinism
        from app.core.utils import now_ts
        with eng.db.transaction() as conn:
            from sqlalchemy import text
            conn.execute(text("UPDATE artifacts SET expires_at = :e WHERE artifact_id=:id"),
                         {"e": now_ts() - 1, "id": meta["artifact_id"]})
        r = c.get(f"/api/v1/artifacts/{meta['artifact_id']}")
        assert r.status_code == 410
        assert r.json()["error"]["code"] == "ARTIFACT_EXPIRED"
    eng.db.dispose()


def test_artifact_reference_in_method_input_resolves_to_descriptor(api):
    client, engine = api.client, api.engine
    upload_plugin(client, kit_zip())
    assert client.post("/plugins/testkit/versions/1.0.0/enable").status_code == 200
    meta = _upload(client, content=b"artifact-bytes", name="payload.bin")
    task = {
        "task_id": "artifact_echo", "name": "Artifact Echo", "version": "1.0.0",
        "entry_node_id": "start", "trigger_types": ["api"],
        "nodes": [
            {"node_id": "start", "node_type": "start", "config": {}},
            method_node("echo1", "testkit.echo", "1.0.0", {"ref": {"$artifact": meta["artifact_id"]}}),
            {"node_id": "end", "node_type": "end", "config": {}},
        ],
        "edges": [{"source": "start", "target": "echo1"}, {"source": "echo1", "target": "end"}],
    }
    assert client.post("/tasks", json=task).status_code == 201
    assert client.post("/tasks/artifact_echo/versions/1.0.0/publish").status_code == 200
    r = client.post("/tasks/artifact_echo/versions/1.0.0/run", json={"input": {}})
    run_id = r.json()["data"]["run"]["run_id"]
    assert poll_run(client, run_id)["status"] == "success"
    r = client.get(f"/runs/{run_id}/nodes", params={"page_size": 500})
    node = next(n for n in r.json()["data"]["items"] if n["node_id"] == "echo1")
    desc = node["output"]["echo"]["ref"]
    assert desc["artifact_id"] == meta["artifact_id"]
    assert desc["size_bytes"] == len(b"artifact-bytes")


def test_node_output_too_large_fails(settings_factory):
    from app.engine import Engine
    from app.main import create_app
    from fastapi.testclient import TestClient
    from tests.support import simple_log_task, poll_run
    s = settings_factory(max_inline_output_bytes=64)
    eng = Engine(s)
    app = create_app(settings=s, engine=eng)
    with TestClient(app) as c:
        upload_plugin(c, kit_zip())
        assert c.post("/plugins/testkit/versions/1.0.0/enable").status_code == 200
        big = "x" * 200
        task = {
            "task_id": "big_out", "name": "Big Output", "version": "1.0.0",
            "entry_node_id": "start", "trigger_types": ["api"],
            "nodes": [
                {"node_id": "start", "node_type": "start", "config": {}},
                method_node("echo1", "testkit.echo", "1.0.0", {"big": big}),
                {"node_id": "end", "node_type": "end", "config": {}},
            ],
            "edges": [{"source": "start", "target": "echo1"}, {"source": "echo1", "target": "end"}],
        }
        assert c.post("/tasks", json=task).status_code == 201
        assert c.post("/tasks/big_out/versions/1.0.0/publish").status_code == 200
        r = c.post("/tasks/big_out/versions/1.0.0/run", json={"input": {}})
        run = poll_run(c, r.json()["data"]["run"]["run_id"])
        assert run["status"] == "failed"
        r = c.get(f"/runs/{run['run_id']}/nodes", params={"page_size": 500})
        node = next(n for n in r.json()["data"]["items"] if n["node_id"] == "echo1")
        assert node["error"]["code"] == "NODE_OUTPUT_TOO_LARGE"
    eng.db.dispose()
