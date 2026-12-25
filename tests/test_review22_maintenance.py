"""22D.4 maintenance independence and observability checks."""
import asyncio
import json
import threading

from sqlalchemy import text

from app.core.utils import now_ts


def test_maintenance_status_reports_health_without_payloads(engine):
    service = engine.notification_service
    sid = service.create_subscription({
        "name": "ops", "url": "https://example.org", "event_types": ["RUN_SUCCEEDED"],
    })["subscription_id"]
    now = now_ts()
    marker = "SENTINEL_PAYLOAD_VALUE"
    with engine.db.transaction() as conn:
        conn.execute(text(
            "INSERT INTO notification_deliveries (delivery_id, subscription_id, event_id, payload_json,"
            " status, attempts, available_at, created_at) VALUES ('dlv_due', :sid, 1, :p, 'pending', 0, :t, :t)"
        ), {"sid": sid, "p": json.dumps({"secret": marker}), "t": now - 30})
    status = engine.maintenance_status()
    assert status["oldest_due_age_seconds"] >= 29
    assert status["active_claims"] == 0
    assert set(status["tasks"]) == {"streams", "artifacts", "retention", "deliveries"}
    for state in status["tasks"].values():
        assert state["failures"] == 0
        assert state["running"] is False
        assert state["last_success_at"] is None
    assert marker not in json.dumps(status)

    with engine.db.transaction() as conn:
        conn.execute(text(
            "UPDATE notification_deliveries SET attempts=1, available_at=:t WHERE delivery_id='dlv_due'"
        ), {"t": now + 30})
    status = engine.maintenance_status()
    assert status["active_claims"] == 1
    assert status["oldest_due_age_seconds"] is None
    assert marker not in json.dumps(status)


def test_readyz_includes_maintenance_status(api):
    response = api.client.get("/readyz")
    assert response.status_code == 200, response.text
    maintenance = response.json()["data"]["maintenance"]
    assert set(maintenance["tasks"]) == {"streams", "artifacts", "retention", "deliveries"}
    assert "oldest_due_age_seconds" in maintenance
    assert "active_claims" in maintenance


def test_blocked_delivery_does_not_delay_stream_deadline(engine, monkeypatch):
    import app.stats
    from test_review22 import _stream

    _job, sid = _stream(engine, "sse")
    with engine.db.transaction() as conn:
        conn.execute(text("UPDATE stream_sessions SET last_data_at=0"))
    blocked = threading.Event()
    release = threading.Event()
    calls = []

    def slow_delivery():
        calls.append(1)
        blocked.set()
        release.wait(timeout=10)
        return 0

    monkeypatch.setattr(engine.notification_service, "deliver_due", slow_delivery)
    monkeypatch.setattr(engine.artifact_service, "sweep", lambda: 0)
    monkeypatch.setattr(app.stats, "run_retention", lambda *a, **k: 0)

    async def scenario():
        task = asyncio.create_task(engine._maintenance_loop())
        try:
            assert await asyncio.to_thread(blocked.wait, 5)
            deadline = asyncio.get_running_loop().time() + 5
            state = "OPEN"
            while asyncio.get_running_loop().time() < deadline:
                with engine.db.read() as conn:
                    state = conn.scalar(
                        text("SELECT state FROM stream_sessions WHERE stream_id=:s"), {"s": sid}
                    )
                if state != "OPEN":
                    break
                await asyncio.sleep(0.02)
            assert state != "OPEN"
            assert not release.is_set()
            assert len(calls) == 1
            release.set()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 5
            while loop.time() < deadline:
                if engine.maintenance_status()["tasks"]["deliveries"]["last_success_at"] is not None:
                    break
                await asyncio.sleep(0.02)
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
    status = engine.maintenance_status()
    assert status["tasks"]["streams"]["last_success_at"] is not None
    assert status["tasks"]["deliveries"]["last_success_at"] is not None
    assert status["tasks"]["deliveries"]["failures"] == 0


def test_stream_cleanup_failures_do_not_block_dispatch_or_retention(engine, monkeypatch):
    import app.stats

    engine.settings.artifact_sweep_interval_seconds = 0.05
    engine.settings.retention_sweep_interval_seconds = 0.05
    stream_failures = []

    def failing_sweep():
        stream_failures.append(1)
        raise RuntimeError("stream cleanup failed")

    delivered = threading.Event()
    retained = threading.Event()
    artifacts = threading.Event()
    monkeypatch.setattr(engine.backend.streams, "sweep", failing_sweep)
    monkeypatch.setattr(engine.notification_service, "deliver_due", lambda: (delivered.set(), 0)[1])
    monkeypatch.setattr(app.stats, "run_retention", lambda *a, **k: (retained.set(), 0)[1])
    monkeypatch.setattr(engine.artifact_service, "sweep", lambda: (artifacts.set(), 0)[1])

    async def scenario():
        task = asyncio.create_task(engine._maintenance_loop())
        try:
            for event in (delivered, artifacts, retained):
                assert await asyncio.to_thread(event.wait, 8)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 8
            while len(stream_failures) < 2 and loop.time() < deadline:
                await asyncio.sleep(0.05)
            assert len(stream_failures) >= 2
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
    status = engine.maintenance_status()
    assert status["tasks"]["streams"]["failures"] >= 2
    assert status["tasks"]["streams"]["last_error_type"] == "RuntimeError"
    assert status["tasks"]["streams"]["last_success_at"] is None
    for name in ("artifacts", "retention", "deliveries"):
        assert status["tasks"][name]["last_success_at"] is not None
        assert status["tasks"][name]["failures"] == 0


def test_maintenance_continues_during_queue_pause_and_waits_on_shutdown(engine, monkeypatch):
    import app.stats
    from app.runtime import QUEUE_PAUSED, set_flag

    set_flag(engine.db, QUEUE_PAUSED, True)
    engine.settings.artifact_sweep_interval_seconds = 0.05
    engine.settings.retention_sweep_interval_seconds = 0.05
    started = threading.Event()
    release = threading.Event()
    completed = threading.Event()

    def dispatch():
        started.set()
        release.wait(timeout=10)
        completed.set()
        return 0

    monkeypatch.setattr(engine.notification_service, "deliver_due", dispatch)
    monkeypatch.setattr(engine.backend.streams, "sweep", lambda: 0)
    monkeypatch.setattr(engine.artifact_service, "sweep", lambda: 0)
    monkeypatch.setattr(app.stats, "run_retention", lambda *a, **k: 0)

    async def scenario():
        task = asyncio.create_task(engine._maintenance_loop())
        engine._maintenance_task = task
        assert await asyncio.to_thread(started.wait, 5)
        shutdown = asyncio.create_task(engine.shutdown())
        await asyncio.sleep(0.1)
        assert not shutdown.done()
        assert engine.notification_service.stopping.is_set()
        release.set()
        await asyncio.wait_for(shutdown, timeout=10)
        await asyncio.gather(task, return_exceptions=True)
        assert completed.is_set()

    asyncio.run(scenario())
    assert engine.notification_service.stopping.is_set()


def test_stopping_stops_new_claims_and_expired_claims_stay_recoverable(engine):
    service = engine.notification_service
    sid = service.create_subscription({
        "name": "ops", "url": "https://example.org", "event_types": ["RUN_SUCCEEDED"],
    })["subscription_id"]
    now = now_ts()
    with engine.db.transaction() as conn:
        conn.execute(text(
            "INSERT INTO notification_deliveries (delivery_id, subscription_id, event_id, payload_json,"
            " status, attempts, available_at, created_at) VALUES ('dlv_1', :sid, 1, '{}', 'pending', 0, :t, :t)"
        ), {"sid": sid, "t": now - 1})
    service.stopping.set()
    assert service.deliver_due(http_post=lambda *a: (200, "ok")) == 0
    item = service.list_deliveries(sid)["items"][0]
    assert item["status"] == "pending" and item["attempts"] == 0
    service.stopping.clear()

    calls = []
    with engine.db.transaction() as conn:
        conn.execute(text(
            "UPDATE notification_deliveries SET attempts=1, available_at=:t WHERE delivery_id='dlv_1'"
        ), {"t": now - 1})
    assert service.deliver_due(
        http_post=lambda url, body, headers: (calls.append(body), (200, "ok"))[1]
    ) == 1
    item = service.list_deliveries(sid)["items"][0]
    assert item["status"] == "delivered" and item["attempts"] == 2
    assert len(calls) == 1
