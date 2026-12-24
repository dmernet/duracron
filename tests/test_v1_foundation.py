"""Tests for document 05: management API v1 foundation, audit, concurrency control."""
from __future__ import annotations

from tests.support import simple_log_task, publish


def _create(client, task):
    r = client.post("/tasks", json=task, headers={"X-Actor-Id": "alice", "X-Request-Id": "req-123"})
    assert r.status_code == 201, r.text
    return r.json()["data"]


def test_meta_endpoint_reports_features(client):
    r = client.get("/api/v1/meta")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["api_version"] == "1"
    assert data["engine_api_version"] == "1.0"
    feats = data["features"]
    for k in ("secrets", "node_logs", "sse", "signals", "artifacts", "notifications"):
        assert feats[k] is True
    assert "metrics" in feats


def test_legacy_aliases_return_deprecation_headers(client):
    task = simple_log_task("legacy_headers")
    r = client.post("/tasks", json=task)
    assert r.status_code == 201
    # legacy (unprefixed) management path returns deprecation + link headers
    assert r.headers.get("deprecation") == "true"
    assert 'rel="successor-version"' in (r.headers.get("link") or "")
    assert "/api/v1/tasks" in (r.headers.get("link") or "")


def test_v1_paths_do_not_return_deprecation_headers(client):
    task = simple_log_task("v1_headers")
    r = client.post("/api/v1/tasks", json=task)
    assert r.status_code == 201
    assert r.headers.get("deprecation") is None


def test_unsupported_api_version_header(client):
    r = client.get("/api/v1/tasks", headers={"X-API-Version": "2"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "API_VERSION_UNSUPPORTED"


def test_invalid_actor_and_request_id_headers(client):
    r = client.get("/api/v1/tasks", headers={"X-Actor-Id": "bad actor!"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INVALID_REQUEST"
    r = client.get("/api/v1/tasks", headers={"X-Request-Id": "bad id!"})
    assert r.status_code == 400


def test_request_id_is_echoed_and_generated(client):
    r = client.get("/api/v1/meta", headers={"X-Request-Id": "abc-123"})
    assert r.headers.get("x-request-id") == "abc-123"
    r = client.get("/api/v1/meta")
    assert r.headers.get("x-request-id")


def test_task_revision_increments_and_if_match(client):
    task = simple_log_task("rev_task")
    data = _create(client, task)
    assert data["revision"] == 1
    # update draft increments revision
    task2 = dict(task)
    task2["description"] = "updated"
    r = client.put("/tasks/rev_task/versions/1.0.0", json=task2, headers={"If-Match": '"1"'})
    assert r.status_code == 200
    assert r.json()["data"]["revision"] == 2
    # stale If-Match -> 409 REVISION_CONFLICT
    r = client.put("/tasks/rev_task/versions/1.0.0", json=task2, headers={"If-Match": '"1"'})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "REVISION_CONFLICT"
    # invalid If-Match syntax -> 400
    r = client.put("/tasks/rev_task/versions/1.0.0", json=task2, headers={"If-Match": "*"})
    assert r.status_code == 400


def test_if_match_required_when_configured(settings_factory):
    from app.engine import Engine
    from app.main import create_app
    from fastapi.testclient import TestClient
    s = settings_factory(require_if_match=True)
    eng = Engine(s)
    app = create_app(settings=s, engine=eng)
    with TestClient(app) as c:
        task = simple_log_task("rev_required")
        r = c.post("/tasks", json=task)
        assert r.status_code == 201
        r = c.put("/tasks/rev_required/versions/1.0.0", json=dict(task))
        assert r.status_code == 428
        assert r.json()["error"]["code"] == "PRECONDITION_REQUIRED"
    eng.db.dispose()


def test_audit_trail_recorded_and_listed(client):
    task = simple_log_task("audit_task")
    _create(client, task)
    r = client.post("/tasks/audit_task/versions/1.0.0/publish")
    assert r.status_code == 200, r.text
    r = client.get("/api/v1/audit", params={"limit": 50})
    assert r.status_code == 200
    items = r.json()["data"]["items"]
    actions = {i["action"] for i in items}
    assert "TASK_CREATE" in actions
    assert "TASK_PUBLISH" in actions
    create_row = next(i for i in items if i["action"] == "TASK_CREATE")
    assert create_row["actor"] == "alice"
    assert create_row["request_id"] == "req-123"
    assert create_row["resource_type"] == "task_version"
    assert create_row["resource_id"] == "audit_task@1.0.0"
    assert create_row["outcome"] == "success"


def test_audit_filters_and_cursor(client):
    task = simple_log_task("audit_filter")
    _create(client, task)
    r = client.get("/api/v1/audit", params={"action": "TASK_CREATE", "limit": 10})
    items = r.json()["data"]["items"]
    assert items and all(i["action"] == "TASK_CREATE" for i in items)
    # cursor shape
    assert "next_after_id" in r.json()["data"]
    assert "has_more" in r.json()["data"]


def test_no_audit_row_for_rejected_request(client):
    r = client.get("/api/v1/audit", params={"limit": 500})
    before = len(r.json()["data"]["items"])
    # a rejected create writes no audit row
    bad = simple_log_task("bad_audit")
    bad.pop("name")
    r = client.post("/tasks", json=bad)
    assert r.status_code == 422
    r = client.get("/api/v1/audit", params={"limit": 500})
    assert len(r.json()["data"]["items"]) == before
