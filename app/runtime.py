"""Runtime flags, queue inspection, and scheduler events (document 10)."""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import text

from app.audit import record_audit
from app.core.logging import get_logger
from app.core.utils import json_loads, now_ts, ts_to_iso
from app.storage.database import DatabaseBackend

logger = get_logger("runtime")

QUEUE_PAUSED = "queue_paused"
SCHEDULER_PAUSED = "scheduler_paused"
ACTIVE_RUN_STATUSES = ("pending", "running", "waiting", "cancelling")


def get_flag(db: DatabaseBackend, key: str) -> bool:
    with db.read() as conn:
        row = conn.execute(text("SELECT value_json FROM runtime_flags WHERE key=:k"), {"k": key}).fetchone()
    if row is None:
        return False
    return bool(json_loads(row._mapping["value_json"], False))


def set_flag(db: DatabaseBackend, key: str, value: bool, *, actor: str = "anonymous",
             request_id: Optional[str] = None, audit_action: Optional[str] = None) -> dict:
    changed = False
    with db.transaction() as conn:
        row = conn.execute(text("SELECT value_json FROM runtime_flags WHERE key=:k"), {"k": key}).fetchone()
        current = bool(json_loads(row._mapping["value_json"], False)) if row is not None else False
        if row is None:
            conn.execute(
                text("INSERT INTO runtime_flags (key, value_json, updated_by, updated_at)"
                     " VALUES (:k, :v, :by, :now)"),
                {"k": key, "v": "true" if value else "false", "by": actor, "now": now_ts()},
            )
            changed = True
        elif current != value:
            conn.execute(
                text("UPDATE runtime_flags SET value_json=:v, updated_by=:by, updated_at=:now WHERE key=:k"),
                {"k": key, "v": "true" if value else "false", "by": actor, "now": now_ts()},
            )
            changed = True
        if changed and audit_action:
            record_audit(conn, actor, request_id, audit_action,
                         "queue" if key == QUEUE_PAUSED else "scheduler", key)
    return {key: value}


def queue_info(db: DatabaseBackend, settings: Any, worker_pool: Any = None) -> dict:
    with db.read() as conn:
        active_runs = conn.execute(
            text("SELECT COUNT(*) AS c FROM runs WHERE status IN ('pending','running','waiting','cancelling')"
                 " AND (run_kind IS NULL OR run_kind = 'production')")
        ).fetchone()._mapping["c"]
        active_test_runs = conn.execute(
            text("SELECT COUNT(*) AS c FROM runs WHERE status IN ('pending','running','waiting','cancelling')"
                 " AND run_kind = 'test'")
        ).fetchone()._mapping["c"]
        pending_jobs = conn.execute(
            text("SELECT COUNT(*) AS c FROM execution_jobs WHERE status='pending'")
        ).fetchone()._mapping["c"]
        running_jobs = conn.execute(
            text("SELECT COUNT(*) AS c FROM execution_jobs WHERE status='running'")
        ).fetchone()._mapping["c"]
        due_retries = conn.execute(
            text("SELECT COUNT(*) AS c FROM execution_jobs WHERE status='pending' AND attempts > 0")
        ).fetchone()._mapping["c"]
        oldest = conn.execute(
            text("SELECT MIN(created_at) AS m FROM execution_jobs WHERE status='pending'")
        ).fetchone()._mapping["m"]
    workers = []
    if worker_pool is not None and hasattr(worker_pool, "worker_snapshot"):
        workers = worker_pool.worker_snapshot()
    return {
        "queue_paused": get_flag(db, QUEUE_PAUSED),
        "scheduler_paused": get_flag(db, SCHEDULER_PAUSED),
        "active_runs": int(active_runs),
        "active_runs_limit": int(settings.max_concurrent_runs),
        "active_test_runs": int(active_test_runs),
        "active_test_runs_limit": int(settings.max_concurrent_test_runs),
        "pending_jobs": int(pending_jobs),
        "running_jobs": int(running_jobs),
        "due_retries": int(due_retries),
        "workers": workers,
        "oldest_pending_job_at": ts_to_iso(oldest),
    }


def record_scheduler_event(db: DatabaseBackend, schedule_id: str, event_type: str, detail: Optional[dict] = None) -> None:
    with db.transaction() as conn:
        conn.execute(
            text("INSERT INTO scheduler_events (schedule_id, event_type, detail_json, created_at)"
                 " VALUES (:sid, :t, :d, :now)"),
            {"sid": schedule_id, "t": event_type,
             "d": __import__("json").dumps(detail) if detail is not None else None, "now": now_ts()},
        )


def list_scheduler_events(db: DatabaseBackend, schedule_id: str, *, event_type: Optional[str] = None,
                          after_id: Optional[int] = None, limit: int = 50) -> dict:
    where = ["schedule_id = :sid"]
    params: dict[str, Any] = {"sid": schedule_id}
    if event_type:
        where.append("event_type = :t")
        params["t"] = event_type
    if after_id is not None:
        where.append("id > :after_id")
        params["after_id"] = after_id
    clause = " WHERE " + " AND ".join(where)
    with db.read() as conn:
        exists = conn.execute(text("SELECT 1 FROM schedules WHERE schedule_id=:sid"), {"sid": schedule_id}).fetchone()
        if exists is None:
            from app.core.errors import SCHEDULE_NOT_FOUND, EngineError
            raise EngineError(SCHEDULE_NOT_FOUND, f"Schedule not found: {schedule_id}",
                              details=[{"schedule_id": schedule_id}])
        rows = conn.execute(
            text(f"SELECT * FROM scheduler_events{clause} ORDER BY id ASC LIMIT :limit + 1"),
            {**params, "limit": limit},
        ).fetchall()
    items = [{
        "id": r._mapping["id"], "schedule_id": r._mapping["schedule_id"],
        "event_type": r._mapping["event_type"], "detail": json_loads(r._mapping.get("detail_json"), None),
        "created_at": ts_to_iso(r._mapping.get("created_at")),
    } for r in rows[:limit]]
    has_more = len(rows) > limit
    return {"items": items, "next_after_id": items[-1]["id"] if items else None, "has_more": has_more}
