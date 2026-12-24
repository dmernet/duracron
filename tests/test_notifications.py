"""Tests for document 13: event subscriptions and failure notifications."""
from __future__ import annotations

import hashlib
import hmac
import json

from tests.support import simple_log_task, poll_run, publish


def _secret(client, name="sub_secret", value="signing-key"):
    assert client.post("/api/v1/secrets", json={"name": name, "value": value}).status_code == 201


def test_subscription_crud(client):
    r = client.post("/api/v1/event-subscriptions", json={
        "name": "ops", "url": "https://example.com/hook", "event_types": ["RUN_FAILED"],
    })
    assert r.status_code == 201
    data = r.json()["data"]
    assert data["subscription_id"].startswith("sub_")
    assert data["revision"] == 1
    assert data["event_types"] == ["RUN_FAILED"]
    # list
    r = client.get("/api/v1/event-subscriptions")
    assert any(i["subscription_id"] == data["subscription_id"] for i in r.json()["data"]["items"])
    # get
    r = client.get(f"/api/v1/event-subscriptions/{data['subscription_id']}")
    assert r.json()["data"]["name"] == "ops"
    # update
    r = client.put(f"/api/v1/event-subscriptions/{data['subscription_id']}", json={"enabled": False})
    assert r.json()["data"]["enabled"] is False
    assert r.json()["data"]["revision"] == 2
    # delete
    r = client.delete(f"/api/v1/event-subscriptions/{data['subscription_id']}")
    assert r.json()["data"]["deleted"] is True
    # invalid
    r = client.post("/api/v1/event-subscriptions", json={"name": "x", "url": "not-a-url", "event_types": []})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "SUBSCRIPTION_INVALID"
    # missing secret
    r = client.post("/api/v1/event-subscriptions", json={
        "name": "x", "url": "https://e.com/h", "event_types": ["RUN_FAILED"], "secret_name": "nope"})
    assert r.status_code == 422


def test_outbox_creates_delivery_for_terminal_run(api):
    client, engine = api.client, api.engine
    r = client.post("/api/v1/event-subscriptions", json={
        "name": "ops", "url": "https://example.com/hook", "event_types": ["RUN_SUCCEEDED"],
    })
    sid = r.json()["data"]["subscription_id"]
    task = simple_log_task("notify_task")
    publish(client, task)
    rid = client.post("/tasks/notify_task/versions/1.0.0/run", json={"input": {}}).json()["data"]["run"]["run_id"]
    assert poll_run(client, rid)["status"] == "success"
    # delivery row should exist
    r = client.get(f"/api/v1/event-subscriptions/{sid}/deliveries")
    items = r.json()["data"]["items"]
    assert items, "expected a delivery row"
    assert items[0]["status"] == "pending"
    assert items[0]["event_type"] == "RUN_SUCCEEDED"


def test_delivery_with_hmac_and_mock(api):
    client, engine = api.client, api.engine
    _secret(client, "sub_secret", "signing-key")
    r = client.post("/api/v1/event-subscriptions", json={
        "name": "ops", "url": "https://example.com/hook", "event_types": ["RUN_SUCCEEDED"],
        "secret_name": "sub_secret",
    })
    sid = r.json()["data"]["subscription_id"]
    task = simple_log_task("notify_hmac")
    publish(client, task)
    client.post("/tasks/notify_hmac/versions/1.0.0/run", json={"input": {}})
    poll_run(client, client.get("/api/v1/runs", params={"run_kind": "all"}).json()["data"]["items"][0]["run_id"])

    captured = {}

    def mock_post(url, body, headers):
        captured["url"] = url
        captured["body"] = body
        captured["headers"] = headers
        # verify signature
        sig = headers.get("X-DuraCron-Signature", "")
        expected = "sha256=" + hmac.new(b"signing-key", body, hashlib.sha256).hexdigest()
        assert sig == expected
        return 200, "ok"

    engine.notification_service.deliver_due(http_post=mock_post)
    assert captured.get("url") == "https://example.com/hook"
    r = client.get(f"/api/v1/event-subscriptions/{sid}/deliveries")
    assert r.json()["data"]["items"][0]["status"] == "delivered"
