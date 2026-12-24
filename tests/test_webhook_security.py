"""Tests for document 12: webhook security, route test, response overrides."""
from __future__ import annotations

import hashlib
import hmac

from tests.support import create_route, http_trigger_task, publish


def _secret(client, name="wh_secret", value="s3cr3t"):
    r = client.post("/api/v1/secrets", json={"name": name, "value": value})
    assert r.status_code == 201, r.text


def _webhook_task(client, task_id="wh_sec_task"):
    task = http_trigger_task(task_id, status_code=200, body={"ok": True})
    publish(client, task)


def test_route_config_validation(client):
    _webhook_task(client)
    # invalid auth type
    r = create_route(client, "sec_a", "wh_sec_task", config={"auth": {"type": "bogus"}}, expect=422)
    assert r["error"]["code"] == "ROUTE_INVALID"
    # invalid ip_allowlist
    r = create_route(client, "sec_b", "wh_sec_task", config={"ip_allowlist": ["not-an-ip"]}, expect=422)
    assert r["error"]["code"] == "ROUTE_INVALID"
    # unknown config key
    r = create_route(client, "sec_c", "wh_sec_task", config={"bogus": 1}, expect=422)
    assert r["error"]["code"] == "ROUTE_INVALID"


def test_webhook_header_auth(client):
    _webhook_task(client)
    _secret(client, "auth_secret", "correct-token")
    create_route(client, "auth_route", "wh_sec_task",
                 config={"auth": {"type": "header", "header": "X-Auth-Token", "secret_name": "auth_secret"}})
    # missing header -> 401
    r = client.post("/webhooks/auth_route", json={"x": 1})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "WEBHOOK_AUTH_FAILED"
    # wrong header -> 401
    r = client.post("/webhooks/auth_route", json={"x": 1}, headers={"X-Auth-Token": "wrong"})
    assert r.status_code == 401
    # correct header -> 200
    r = client.post("/webhooks/auth_route", json={"x": 1}, headers={"X-Auth-Token": "correct-token"})
    assert r.status_code == 200


def test_webhook_hmac_auth(client):
    _webhook_task(client)
    _secret(client, "hmac_secret", "hmac-key")
    create_route(client, "hmac_route", "wh_sec_task",
                 config={"auth": {"type": "hmac_sha256", "header": "X-Signature", "secret_name": "hmac_secret"}})
    body = b'{"x":1}'
    sig = hmac.new(b"hmac-key", body, hashlib.sha256).hexdigest()
    r = client.post("/webhooks/hmac_route", content=body,
                    headers={"Content-Type": "application/json", "X-Signature": sig})
    assert r.status_code == 200
    # bad signature -> 401
    r = client.post("/webhooks/hmac_route", content=body,
                    headers={"Content-Type": "application/json", "X-Signature": "0" * 64})
    assert r.status_code == 401


def test_webhook_ip_allowlist(client):
    _webhook_task(client)
    create_route(client, "ip_route", "wh_sec_task", config={"ip_allowlist": ["192.0.2.0/24"]})
    # test client peer is not in allowlist -> 403
    r = client.post("/webhooks/ip_route", json={"x": 1})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "WEBHOOK_IP_FORBIDDEN"


def test_route_test_endpoint(client):
    _webhook_task(client)
    route = create_route(client, "test_route", "wh_sec_task")
    r = client.post(f"/api/v1/routes/{route['route_id']}/test", json={"body": {"x": 1}})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["would_accept"] is True
    assert data["input_valid"] is True
    assert data["route"]["path"] == "test_route"
    assert data["auth_type"] == "none"
    assert data["rate_limited"] is False
    # unknown route -> 404
    assert client.post("/api/v1/routes/nope/test", json={}).status_code == 404
