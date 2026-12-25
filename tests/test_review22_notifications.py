"""22D.1-D.3 notification outbox, guarded delivery attempts and event validation."""
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.errors import EngineError
from app.core.utils import now_ts


class Crash(BaseException):
    """Simulates an abrupt process death between claim commit and completion."""


def _prepared(engine, *, max_attempts=5, rows=1):
    service = engine.notification_service
    engine.settings.notification_max_attempts = max_attempts
    engine.settings.notification_claim_seconds = 60
    sid = service.create_subscription({
        "name": "ops", "url": "https://example.org", "event_types": ["RUN_SUCCEEDED"],
    })["subscription_id"]
    now = 1_700_000_000.0
    with engine.db.transaction() as conn:
        for index in range(rows):
            conn.execute(text(
                "INSERT INTO notification_deliveries (delivery_id, subscription_id, event_id,"
                " payload_json, status, attempts, available_at, created_at)"
                " VALUES (:did, :sid, :eid, '{}', 'pending', 0, :t, :t)"
            ), {"did": f"dlv_{index}", "sid": sid, "eid": index + 1, "t": now - 1})
    return service, sid, now


def _row(engine, delivery_id="dlv_0"):
    with engine.db.read() as conn:
        return dict(conn.execute(
            text("SELECT * FROM notification_deliveries WHERE delivery_id=:d"), {"d": delivery_id}
        ).one()._mapping)


def _make_due(engine, at):
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE notification_deliveries SET available_at=:t"), {"t": at})


def test_retry_backoff_sequence_and_dead_at_limit(engine, monkeypatch):
    service, sid, now = _prepared(engine, max_attempts=5)
    monkeypatch.setattr("app.notifications.now_ts", lambda: now)
    monkeypatch.setattr("app.notifications.random.uniform", lambda a, b: 1.0)
    calls = []

    def post(*args):
        calls.append(args[1])
        return 503, "busy"

    for attempt, expected in enumerate((5, 10, 20, 40), start=1):
        assert service.deliver_due(http_post=post) == 0
        row = _row(engine)
        assert row["attempts"] == attempt
        assert row["status"] == "failed"
        assert row["available_at"] == pytest.approx(now + expected)
        assert row["last_status_code"] == 503
        assert row["last_error"] == "HTTP 503: busy"
        _make_due(engine, now - 1)
    assert service.deliver_due(http_post=post) == 0
    row = _row(engine)
    assert row["attempts"] == 5 and row["status"] == "dead"
    assert row["available_at"] == pytest.approx(now)
    assert row["last_error"] == "HTTP 503: busy"
    _make_due(engine, now - 1)
    assert service.deliver_due(http_post=post) == 0
    assert len(calls) == 5
    assert _row(engine)["attempts"] == 5


def test_single_attempt_limit_dead_after_first_failure(engine, monkeypatch):
    service, sid, now = _prepared(engine, max_attempts=1)
    monkeypatch.setattr("app.notifications.now_ts", lambda: now)
    monkeypatch.setattr("app.notifications.random.uniform", lambda a, b: 1.0)
    calls = []
    assert service.deliver_due(http_post=lambda *a: (calls.append(1), (503, "busy"))[1]) == 0
    row = _row(engine)
    assert row["attempts"] == 1 and row["status"] == "dead"
    assert row["available_at"] == pytest.approx(now)
    assert len(calls) == 1


def test_missing_secret_consumes_attempts_without_http(engine, monkeypatch):
    service, sid, now = _prepared(engine, max_attempts=3)
    monkeypatch.setattr("app.notifications.now_ts", lambda: now)
    monkeypatch.setattr("app.notifications.random.uniform", lambda a, b: 1.0)
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE event_subscriptions SET secret_name='missing' WHERE subscription_id=:sid"),
                     {"sid": sid})
    calls = []

    def post(*args):
        calls.append(1)
        return 200, "ok"

    for attempt in (1, 2):
        assert service.deliver_due(http_post=post) == 0
        row = _row(engine)
        assert row["attempts"] == attempt and row["status"] == "failed"
        assert row["last_error"] == "SECRET_NOT_FOUND"
        assert row["available_at"] == pytest.approx(now + (5 if attempt == 1 else 10))
        _make_due(engine, now - 1)
    assert service.deliver_due(http_post=post) == 0
    row = _row(engine)
    assert row["attempts"] == 3 and row["status"] == "dead"
    assert row["last_error"] == "SECRET_NOT_FOUND"
    assert calls == []


def test_restored_secret_delivers_after_prior_failures(engine, monkeypatch):
    service, sid, now = _prepared(engine, max_attempts=3)
    monkeypatch.setattr("app.notifications.now_ts", lambda: now)
    monkeypatch.setattr("app.notifications.random.uniform", lambda a, b: 1.0)
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE event_subscriptions SET secret_name='missing' WHERE subscription_id=:sid"),
                     {"sid": sid})
    assert service.deliver_due(http_post=lambda *a: (200, "ok")) == 0
    _make_due(engine, now - 1)
    service.secret_service.create_secret({"name": "missing", "value": "shh"})
    calls = []
    assert service.deliver_due(http_post=lambda url, body, headers: (calls.append(headers), (200, "ok"))[1]) == 1
    row = _row(engine)
    assert row["status"] == "delivered" and row["attempts"] == 2
    assert row["last_error"] is None and row["last_status_code"] == 200
    assert len(calls) == 1
    assert calls[0]["X-DuraCron-Signature"].startswith("sha256=")


def test_crash_after_final_claim_settles_dead_without_another_request(engine, monkeypatch):
    service, sid, now = _prepared(engine, max_attempts=2)
    clock = {"now": now}
    monkeypatch.setattr("app.notifications.now_ts", lambda: clock["now"])
    monkeypatch.setattr("app.notifications.random.uniform", lambda a, b: 1.0)
    # Advance the row to one remaining attempt.
    assert service.deliver_due(http_post=lambda *a: (503, "busy")) == 0
    _make_due(engine, now - 1)
    calls = []

    def crash(*args):
        calls.append(1)
        raise Crash()

    with pytest.raises(Crash):
        service.deliver_due(http_post=crash)
    row = _row(engine)
    assert row["attempts"] == 2 and row["status"] == "failed"
    assert row["available_at"] == pytest.approx(now + 60)
    assert len(calls) == 1

    # Move past the claim expiry: the crashed final attempt is settled as exhausted.
    clock["now"] = now + 61
    assert service.deliver_due(http_post=lambda *a: (calls.append(2), (200, "ok"))[1]) == 0
    row = _row(engine)
    assert row["status"] == "dead" and row["attempts"] == 2
    assert len(calls) == 1


@pytest.mark.parametrize("status", [200, 503])
@pytest.mark.parametrize("rows", [1, 2])
def test_disable_and_reenable_before_completion_keeps_dead(engine, monkeypatch, status, rows):
    service, sid, now = _prepared(engine, max_attempts=5, rows=rows)
    monkeypatch.setattr("app.notifications.now_ts", lambda: now)
    calls = []

    def post(*args):
        calls.append(args[1])
        service.update_subscription(sid, {"enabled": False})
        service.update_subscription(sid, {"enabled": True})
        return status, "body"

    assert service.deliver_due(http_post=post) == 0
    assert len(calls) == 1
    for index in range(rows):
        row = _row(engine, f"dlv_{index}")
        assert row["status"] == "dead"
        assert row["last_error"] == "SUBSCRIPTION_DISABLED"
    assert _row(engine, "dlv_0")["attempts"] == 1
    if rows == 2:
        assert _row(engine, "dlv_1")["attempts"] == 0
    _make_due(engine, now - 1)
    assert service.deliver_due(http_post=post) == 0
    assert len(calls) == 1


def test_stale_completion_cannot_overwrite_newer_attempt(engine, monkeypatch):
    service, sid, now = _prepared(engine, max_attempts=5)
    monkeypatch.setattr("app.notifications.now_ts", lambda: now)
    monkeypatch.setattr("app.notifications.random.uniform", lambda a, b: 1.0)
    assert service.deliver_due(http_post=lambda *a: (503, "busy")) == 0
    first = _row(engine)
    _make_due(engine, now - 1)
    assert service.deliver_due(http_post=lambda *a: (200, "ok")) == 1
    stale = {
        "delivery_id": "dlv_0", "attempts": 1,
        "available_at": first["available_at"], "payload_json": "{}",
    }
    assert service._complete(stale, None, "HTTP 503: busy") == 0
    row = _row(engine)
    assert row["status"] == "delivered" and row["attempts"] == 2
    assert row["last_status_code"] == 200 and row["last_error"] is None


def test_outbox_targeted_duplicates_stable_payload_and_disabled_recipient(engine):
    service = engine.notification_service
    enabled = service.create_subscription({
        "name": "enabled", "url": "https://example.org", "event_types": ["RUN_SUCCEEDED"],
    })["subscription_id"]
    disabled = service.create_subscription({
        "name": "disabled", "url": "https://example.org", "event_types": ["RUN_SUCCEEDED"],
        "enabled": False,
    })["subscription_id"]
    from test_backend_recovery import _submit
    from support import simple_log_task
    rid = _submit(engine, simple_log_task("outbox"))
    now = now_ts()
    with engine.db.transaction() as conn:
        service.create_deliveries_tx(conn, rid, "RUN_SUCCEEDED", 1, {"k": "v"}, now)
        service.create_deliveries_tx(conn, rid, "RUN_SUCCEEDED", 1, {"k": "v"}, now)
        service.create_deliveries_tx(conn, rid, "RUN_SUCCEEDED", 2, {"k": "v2"}, now)
    with engine.db.read() as conn:
        rows = [dict(r._mapping) for r in conn.execute(
            text("SELECT * FROM notification_deliveries ORDER BY event_id")
        ).fetchall()]
    assert len(rows) == 2
    assert {r["subscription_id"] for r in rows} == {enabled}
    assert disabled not in {r["subscription_id"] for r in rows}
    assert [r["event_id"] for r in rows] == [1, 2]
    assert '"event_id":1' in rows[0]["payload_json"]
    assert rows[0]["payload_json"] != rows[1]["payload_json"]


def test_interrupted_run_notifies_configured_subscription(engine):
    service = engine.notification_service
    sid = service.create_subscription({
        "name": "interrupted", "url": "https://example.org", "event_types": ["RUN_INTERRUPTED"],
    })["subscription_id"]
    from test_backend_recovery import _submit
    from support import simple_log_task
    rid = _submit(engine, simple_log_task("interrupt"))
    with engine.db.transaction() as conn:
        conn.execute(text("DELETE FROM execution_jobs"))
    engine.recovery.run_once(periodic=True)
    assert engine.backend.get_run_status(rid)["status"] == "interrupted"
    with engine.db.read() as conn:
        rows = conn.execute(text(
            "SELECT d.delivery_id, d.payload_json FROM notification_deliveries d"
            " JOIN event_subscriptions s ON s.subscription_id=d.subscription_id"
            " WHERE s.subscription_id=:sid"
        ), {"sid": sid}).fetchall()
        events = conn.scalar(text(
            "SELECT count(*) FROM execution_events WHERE event_type='RUN_INTERRUPTED'"
        ))
    assert events == 1
    assert len(rows) == 1
    assert '"event_type":"RUN_INTERRUPTED"' in rows[0]._mapping["payload_json"]


def test_event_type_validation_rejects_nested_values_without_mutation(client):
    url = "/api/v1/event-subscriptions"
    base = {"name": "x", "url": "https://example.invalid"}
    invalid = [[{}], [[]], [None], ["RUN_SUCCEEDED", "RUN_SUCCEEDED"], [], ["invalid"]]
    for event_types in invalid:
        response = client.post(url, json={**base, "event_types": event_types})
        assert response.status_code == 422, (event_types, response.text)
        assert response.json()["error"]["code"] == "SUBSCRIPTION_INVALID"
        assert any(d.get("field") == "event_types" for d in response.json()["error"].get("details", []))
    with client.app.state.engine.db.read() as conn:
        assert conn.scalar(text("SELECT count(*) FROM event_subscriptions")) == 0
    created = client.post(url, json={**base, "event_types": ["RUN_SUCCEEDED"]})
    assert created.status_code == 201, created.text
    sid = created.json()["data"]["subscription_id"]
    for event_types in invalid:
        response = client.put(f"{url}/{sid}", json={"event_types": event_types})
        assert response.status_code == 422, (event_types, response.text)
        assert response.json()["error"]["code"] == "SUBSCRIPTION_INVALID"
    with client.app.state.engine.db.read() as conn:
        assert conn.scalar(text("SELECT event_types_json FROM event_subscriptions")) == '["RUN_SUCCEEDED"]'
    assert client.put(f"{url}/{sid}", json={"event_types": ["RUN_FAILED", "RUN_CANCELLED"]}).status_code == 200
