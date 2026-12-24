"""Event subscriptions and the notification delivery outbox (document 13)."""
from __future__ import annotations

import hashlib
import hmac
import json
import random
import threading
import uuid
from typing import Any, Optional

from sqlalchemy import text

from app.audit import record_audit
from app.core.errors import SUBSCRIPTION_INVALID, SUBSCRIPTION_NOT_FOUND, EngineError
from app.core.logging import get_logger
from app.core.utils import canonical_json, json_loads, new_id, now_ts, ts_to_iso
from app.storage.database import DatabaseBackend

logger = get_logger("notifications")

EVENT_TYPES = {"RUN_SUCCEEDED", "RUN_FAILED", "RUN_CANCELLED", "RUN_INTERRUPTED"}


def _subscription_from_row(m: dict) -> dict:
    return {
        "subscription_id": m["subscription_id"],
        "name": m["name"],
        "url": m["url"],
        "secret_name": m.get("secret_name"),
        "event_types": json_loads(m.get("event_types_json"), []),
        "enabled": bool(int(m.get("enabled") or 0)),
        "revision": m.get("revision", 1),
        "created_by": m.get("created_by"),
        "updated_by": m.get("updated_by"),
        "created_at": ts_to_iso(m.get("created_at")),
        "updated_at": ts_to_iso(m.get("updated_at")),
    }


class NotificationService:
    def __init__(self, db: DatabaseBackend, settings: Any, secret_service: Any) -> None:
        self.db = db
        self.settings = settings
        self.secret_service = secret_service
        self._claim_lock = threading.Lock()

    # ------------------------------------------------------------------
    # subscription CRUD
    # ------------------------------------------------------------------
    def _validate(self, body: dict, *, existing: Optional[dict] = None) -> dict:
        merged = dict(existing or {})
        merged.update(body)
        fields = {"name", "url", "secret_name", "event_types", "enabled"}
        unknown = sorted(set(body.keys()) - fields)
        if unknown:
            raise EngineError(SUBSCRIPTION_INVALID, f"Unknown field(s): {', '.join(unknown)}",
                              details=[{"field": k, "code": "UNKNOWN_FIELD"} for k in unknown])
        errors: list[dict] = []
        name = merged.get("name")
        if not isinstance(name, str) or not (1 <= len(name) <= 255):
            errors.append({"field": "name", "code": "INVALID", "message": "name must be 1-255 characters"})
        url = merged.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")) or len(url) > 2048 or "#" in url:
            errors.append({"field": "url", "code": "INVALID", "message": "url must be an absolute http/https URL"})
        event_types = merged.get("event_types")
        if not isinstance(event_types, list) or not event_types or len(set(event_types)) != len(event_types):
            errors.append({"field": "event_types", "code": "INVALID", "message": "event_types must be a non-empty unique array"})
        elif any(t not in EVENT_TYPES for t in event_types):
            errors.append({"field": "event_types", "code": "INVALID",
                           "message": f"event_types must be one of {sorted(EVENT_TYPES)}"})
        secret_name = merged.get("secret_name")
        if secret_name is not None and secret_name != "" and not self.secret_service.secret_exists(secret_name):
            errors.append({"field": "secret_name", "code": "SECRET_NOT_FOUND",
                           "message": f"Secret not found: {secret_name}"})
        enabled = merged.get("enabled", True)
        if not isinstance(enabled, bool):
            errors.append({"field": "enabled", "code": "INVALID", "message": "enabled must be a boolean"})
        if errors:
            raise EngineError(SUBSCRIPTION_INVALID, "Event subscription is invalid", details=errors)
        return {
            "name": name, "url": url, "secret_name": secret_name or None,
            "event_types": event_types, "enabled": enabled,
        }

    def create_subscription(self, body: dict, *, actor: str = "anonymous",
                            request_id: Optional[str] = None) -> dict:
        clean = self._validate(body)
        now = now_ts()
        sid = "sub_" + uuid.uuid4().hex
        with self.db.transaction() as conn:
            conn.execute(
                text(
                    "INSERT INTO event_subscriptions (subscription_id, name, url, secret_name, event_types_json,"
                    " enabled, revision, created_by, updated_by, created_at, updated_at)"
                    " VALUES (:sid, :n, :u, :sn, :et, :en, 1, :actor, :actor, :now, :now)"
                ),
                {"sid": sid, "n": clean["name"], "u": clean["url"], "sn": clean["secret_name"],
                 "et": json.dumps(clean["event_types"], ensure_ascii=False),
                 "en": 1 if clean["enabled"] else 0, "actor": actor, "now": now},
            )
            record_audit(conn, actor, request_id, "SUBSCRIPTION_CREATE", "event_subscription", sid)
            row = conn.execute(text("SELECT * FROM event_subscriptions WHERE subscription_id=:sid"),
                               {"sid": sid}).fetchone()
            return _subscription_from_row(dict(row._mapping))

    def list_subscriptions(self, *, page: int = 1, page_size: int = 20) -> dict:
        with self.db.read() as conn:
            total = conn.execute(text("SELECT COUNT(*) AS c FROM event_subscriptions")).fetchone()._mapping["c"]
            rows = conn.execute(
                text("SELECT * FROM event_subscriptions ORDER BY subscription_id ASC LIMIT :l OFFSET :o"),
                {"l": page_size, "o": (page - 1) * page_size},
            ).fetchall()
        return {"total": int(total), "page": page, "page_size": page_size,
                "items": [_subscription_from_row(dict(r._mapping)) for r in rows]}

    def get_subscription(self, sid: str) -> dict:
        with self.db.read() as conn:
            row = conn.execute(text("SELECT * FROM event_subscriptions WHERE subscription_id=:sid"),
                               {"sid": sid}).fetchone()
        if row is None:
            raise EngineError(SUBSCRIPTION_NOT_FOUND, f"Event subscription not found: {sid}",
                              details=[{"subscription_id": sid}])
        return _subscription_from_row(dict(row._mapping))

    def update_subscription(self, sid: str, body: dict, *, actor: str = "anonymous",
                            request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        if not body:
            raise EngineError("INVALID_REQUEST", "At least one field must be present", details=[])
        existing = self.get_subscription(sid)
        clean = self._validate(body, existing=existing)
        now = now_ts()
        with self.db.transaction() as conn:
            row = conn.execute(text("SELECT * FROM event_subscriptions WHERE subscription_id=:sid"),
                               {"sid": sid}).fetchone()
            if if_match is not None and if_match != row._mapping["revision"]:
                raise EngineError("REVISION_CONFLICT", "If-Match revision does not match",
                                  details={"resource_type": "event_subscription", "resource_id": sid})
            was_enabled = bool(int(row._mapping["enabled"] or 0))
            conn.execute(
                text(
                    "UPDATE event_subscriptions SET name=:n, url=:u, secret_name=:sn, event_types_json=:et,"
                    " enabled=:en, revision=revision+1, updated_by=:actor, updated_at=:now WHERE subscription_id=:sid"
                ),
                {"sid": sid, "n": clean["name"], "u": clean["url"], "sn": clean["secret_name"],
                 "et": json.dumps(clean["event_types"], ensure_ascii=False),
                 "en": 1 if clean["enabled"] else 0, "actor": actor, "now": now},
            )
            if was_enabled and not clean["enabled"]:
                conn.execute(
                    text("UPDATE notification_deliveries SET status='dead', last_error='SUBSCRIPTION_DISABLED'"
                         " WHERE subscription_id=:sid AND status IN ('pending','failed')"),
                    {"sid": sid},
                )
            record_audit(conn, actor, request_id, "SUBSCRIPTION_UPDATE", "event_subscription", sid)
            row2 = conn.execute(text("SELECT * FROM event_subscriptions WHERE subscription_id=:sid"),
                                {"sid": sid}).fetchone()
            return _subscription_from_row(dict(row2._mapping))

    def delete_subscription(self, sid: str, *, actor: str = "anonymous",
                            request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        with self.db.transaction() as conn:
            row = conn.execute(text("SELECT * FROM event_subscriptions WHERE subscription_id=:sid"),
                               {"sid": sid}).fetchone()
            if row is None:
                raise EngineError(SUBSCRIPTION_NOT_FOUND, f"Event subscription not found: {sid}",
                                  details=[{"subscription_id": sid}])
            if if_match is not None and if_match != row._mapping["revision"]:
                raise EngineError("REVISION_CONFLICT", "If-Match revision does not match",
                                  details={"resource_type": "event_subscription", "resource_id": sid})
            conn.execute(text("DELETE FROM notification_deliveries WHERE subscription_id=:sid"), {"sid": sid})
            conn.execute(text("DELETE FROM event_subscriptions WHERE subscription_id=:sid"), {"sid": sid})
            record_audit(conn, actor, request_id, "SUBSCRIPTION_DELETE", "event_subscription", sid)
        return {"subscription_id": sid, "deleted": True}

    # ------------------------------------------------------------------
    # outbox creation (called inside the event transaction)
    # ------------------------------------------------------------------
    def create_deliveries_tx(self, conn: Any, run_id: str, event_type: str, event_id: int,
                             data: Any, now: float) -> None:
        run = conn.execute(text("SELECT * FROM runs WHERE run_id=:rid"), {"rid": run_id}).fetchone()
        if run is None:
            return
        rm = dict(run._mapping)
        if rm.get("run_kind") == "test":
            return
        subs = conn.execute(
            text("SELECT * FROM event_subscriptions WHERE enabled=1"), {}
        ).fetchall()
        payload_data = {
            "delivery_id": None,  # filled per subscription
            "event_id": event_id, "event_type": event_type, "run_id": run_id,
            "task_id": rm["task_id"], "task_version": rm["task_version"],
            "occurred_at": ts_to_iso(now), "data": data,
        }
        for s in subs:
            sm = dict(s._mapping)
            event_types = json_loads(sm.get("event_types_json"), [])
            if event_type not in event_types:
                continue
            delivery_id = "dlv_" + uuid.uuid4().hex
            payload = dict(payload_data)
            payload["delivery_id"] = delivery_id
            body = canonical_json(payload)
            try:
                conn.execute(
                    text(
                        "INSERT INTO notification_deliveries (delivery_id, subscription_id, event_id, payload_json,"
                        " status, attempts, available_at, created_at) VALUES (:did, :sid, :eid, :p, 'pending', 0, :av, :now)"
                    ),
                    {"did": delivery_id, "sid": sm["subscription_id"], "eid": event_id,
                     "p": body, "av": now, "now": now},
                )
            except Exception:  # noqa: BLE001 - unique constraint on (subscription_id, event_id)
                pass

    # ------------------------------------------------------------------
    # delivery worker
    # ------------------------------------------------------------------
    def deliver_due(self, http_post: Any = None) -> int:
        """Claim and deliver due rows. Returns the number delivered."""
        with self._claim_lock:
            now = now_ts()
            with self.db.transaction() as conn:
                rows = conn.execute(
                    text("SELECT * FROM notification_deliveries WHERE status IN ('pending','failed')"
                         " AND available_at <= :now ORDER BY id ASC LIMIT 20"),
                    {"now": now},
                ).fetchall()
                claims = []
                for r in rows:
                    m = dict(r._mapping)
                    conn.execute(
                        text("UPDATE notification_deliveries SET attempts = attempts + 1,"
                             " available_at = :av WHERE delivery_id = :did"),
                        {"av": now + int(self.settings.notification_claim_seconds), "did": m["delivery_id"]},
                    )
                    claims.append(m)
            delivered = 0
            for m in claims:
                try:
                    self._deliver_one(m, http_post)
                    delivered += 1
                except Exception:  # noqa: BLE001
                    logger.exception("delivery attempt failed for %s", m["delivery_id"])
            return delivered

    def _deliver_one(self, m: dict, http_post: Any = None) -> None:
        now = now_ts()
        sid = m["subscription_id"]
        sub = self.get_subscription(sid)
        if not sub["enabled"]:
            self._finish(m["delivery_id"], "dead", None, "SUBSCRIPTION_DISABLED", None)
            return
        if sub["secret_name"]:
            try:
                secret = self.secret_service.get_value(sub["secret_name"])
            except EngineError:
                self._finish(m["delivery_id"], None, None, "SECRET_NOT_FOUND", None)
                return
            signature = "sha256=" + hmac.new(secret.encode("utf-8"),
                                             m["payload_json"].encode("utf-8"), hashlib.sha256).hexdigest()
            headers = {"Content-Type": "application/json", "X-DuraCron-Signature": signature}
        else:
            headers = {"Content-Type": "application/json"}
        try:
            if http_post is not None:
                status_code, body_text = http_post(sub["url"], m["payload_json"].encode("utf-8"), headers)
            else:
                import httpx
                resp = httpx.post(sub["url"], content=m["payload_json"].encode("utf-8"), headers=headers,
                                  timeout=float(self.settings.notification_timeout_seconds),
                                  follow_redirects=False)
                status_code, body_text = resp.status_code, resp.text
        except Exception as exc:  # noqa: BLE001
            self._handle_failure(m, f"{type(exc).__name__}: {str(exc)[:200]}", None)
            return
        if 200 <= status_code < 300:
            self._finish(m["delivery_id"], "delivered", status_code, None, now)
        else:
            self._handle_failure(m, f"HTTP {status_code}: {body_text[:512]}", status_code)

    def _handle_failure(self, m: dict, error: str, status_code: Optional[int]) -> None:
        attempts = int(m.get("attempts") or 0)
        if attempts < int(self.settings.notification_max_attempts):
            backoff = min(300, 5 * (2 ** (attempts - 1))) * random.uniform(0.7, 1.3)
            with self.db.transaction() as conn:
                conn.execute(
                    text("UPDATE notification_deliveries SET status='failed', available_at=:av,"
                         " last_error=:err, last_status_code=:sc WHERE delivery_id=:did"),
                    {"av": now_ts() + backoff, "err": error[:1024], "sc": status_code, "did": m["delivery_id"]},
                )
        else:
            self._finish(m["delivery_id"], "dead", status_code, error[:1024], None)

    def _finish(self, delivery_id: str, status: Optional[str], status_code: Optional[int],
                error: Optional[str], delivered_at: Optional[float]) -> None:
        sets = []
        params: dict[str, Any] = {"did": delivery_id}
        if status:
            sets.append("status = :status")
            params["status"] = status
        sets.append("last_status_code = :sc")
        params["sc"] = status_code
        if error is not None:
            sets.append("last_error = :err")
            params["err"] = error[:1024]
        if delivered_at is not None:
            sets.append("delivered_at = :da")
            params["da"] = delivered_at
        with self.db.transaction() as conn:
            conn.execute(text(f"UPDATE notification_deliveries SET {', '.join(sets)} WHERE delivery_id = :did"), params)

    def list_deliveries(self, sid: str, *, status: Optional[str] = None,
                        after_id: Optional[int] = None, limit: int = 50) -> dict:
        self.get_subscription(sid)  # 404 check
        where = ["subscription_id = :sid"]
        params: dict[str, Any] = {"sid": sid}
        if status:
            where.append("status = :status")
            params["status"] = status
        if after_id is not None:
            where.append("id > :after_id")
            params["after_id"] = after_id
        clause = " WHERE " + " AND ".join(where)
        with self.db.read() as conn:
            rows = conn.execute(
                text(
                    f"SELECT d.*, e.event_type AS et FROM notification_deliveries d"
                    f" LEFT JOIN execution_events e ON e.id = d.event_id{clause} ORDER BY d.id ASC LIMIT :l + 1"
                ),
                {**params, "l": limit},
            ).fetchall()
        items = [{
            "id": r._mapping["id"], "delivery_id": r._mapping["delivery_id"],
            "event_id": r._mapping["event_id"], "event_type": r._mapping.get("et"),
            "status": r._mapping["status"], "attempts": r._mapping["attempts"],
            "last_status_code": r._mapping.get("last_status_code"),
            "last_error": r._mapping.get("last_error"),
            "created_at": ts_to_iso(r._mapping.get("created_at")),
            "delivered_at": ts_to_iso(r._mapping.get("delivered_at")),
        } for r in rows[:limit]]
        has_more = len(rows) > limit
        return {"items": items, "next_after_id": items[-1]["id"] if items else None, "has_more": has_more}
