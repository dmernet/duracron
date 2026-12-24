"""Observability: node logs and event feeds (document 08).

Node logs are best-effort, bounded, and redacted before persistence. Events are
the single durable source for polling feeds and SSE replay.
"""
from __future__ import annotations

import json
import threading
from typing import Any, Optional

from sqlalchemy import text

from app.core.errors import RUN_NOT_FOUND, EngineError
from app.core.logging import get_logger
from app.core.utils import json_loads, now_ts, ts_to_iso
from app.execution.resolve import redact_value
from app.storage.database import DatabaseBackend

logger = get_logger("observability")

LEVELS = {"debug", "info", "warn", "error"}
TRUNCATED_MARKER = "*** LOG_TRUNCATED ***"


class NodeLogService:
    """Worker-side node log writer with per-execution sequencing and byte caps."""

    def __init__(self, db: DatabaseBackend, settings: Any) -> None:
        self.db = db
        self.settings = settings
        self._lock = threading.Lock()
        self._bytes_used: dict[str, int] = {}
        self._truncated: set[str] = set()

    def write(self, execution_id: str, run_id: str, node_id: str, level: str, message: str,
              redaction: Optional[set] = None) -> None:
        level = str(level).lower() if level in LEVELS else "info"
        if redaction:
            message = redact_value(message, redaction)
            message = str(message)
        cap = int(self.settings.node_log_max_bytes)
        with self._lock:
            used = self._bytes_used.get(execution_id, 0)
            if execution_id in self._truncated:
                return  # already truncated: drop all later entries
            size = len(message.encode("utf-8"))
            if used + size > cap:
                self._truncated.add(execution_id)
                self._flush_one(execution_id, run_id, node_id, "error", TRUNCATED_MARKER)
                return
            self._bytes_used[execution_id] = used + size
        try:
            self._flush_one(execution_id, run_id, node_id, level, message)
        except Exception:  # noqa: BLE001 - logs are best-effort
            logger.exception("node log write failed for execution %s", execution_id)

    def _flush_one(self, execution_id: str, run_id: str, node_id: str, level: str, message: str) -> None:
        with self.db.transaction() as conn:
            row = conn.execute(
                text("SELECT COALESCE(MAX(seq), 0) AS m FROM node_logs WHERE execution_id=:eid"),
                {"eid": execution_id},
            ).fetchone()
            seq = int(row._mapping["m"]) + 1
            conn.execute(
                text(
                    "INSERT INTO node_logs (run_id, execution_id, node_id, seq, level, message, created_at)"
                    " VALUES (:rid, :eid, :nid, :seq, :level, :msg, :now)"
                ),
                {"rid": run_id, "eid": execution_id, "nid": node_id, "seq": seq,
                 "level": level, "msg": message, "now": now_ts()},
            )

    def list_run_logs(self, run_id: str, *, after_id: Optional[int] = None, limit: int = 100,
                      level: Optional[str] = None, node_id: Optional[str] = None) -> dict:
        if not self._run_exists(run_id):
            raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
        where = ["run_id = :rid"]
        params: dict[str, Any] = {"rid": run_id}
        if after_id is not None:
            where.append("id > :after_id")
            params["after_id"] = after_id
        if level:
            where.append("level = :level")
            params["level"] = level
        if node_id:
            where.append("node_id = :node_id")
            params["node_id"] = node_id
        clause = " WHERE " + " AND ".join(where)
        with self.db.read() as conn:
            rows = conn.execute(
                text(f"SELECT * FROM node_logs{clause} ORDER BY id ASC LIMIT :limit + 1"),
                {**params, "limit": limit},
            ).fetchall()
        items = []
        for r in rows[:limit]:
            m = dict(r._mapping)
            items.append({
                "id": m["id"], "run_id": m["run_id"], "execution_id": m["execution_id"],
                "node_id": m["node_id"], "seq": m["seq"], "level": m["level"],
                "message": m["message"], "created_at": ts_to_iso(m.get("created_at")),
            })
        has_more = len(rows) > limit
        next_after_id = items[-1]["id"] if items else None
        return {"items": items, "next_after_id": next_after_id, "has_more": has_more}

    def _run_exists(self, run_id: str) -> bool:
        with self.db.read() as conn:
            return conn.execute(text("SELECT 1 FROM runs WHERE run_id=:rid"), {"rid": run_id}).fetchone() is not None


def list_run_events(db: DatabaseBackend, run_id: str, *, after_id: Optional[int] = None,
                    event_type: Optional[str] = None, node_id: Optional[str] = None,
                    limit: int = 100) -> dict:
    with db.read() as conn:
        run = conn.execute(text("SELECT 1 FROM runs WHERE run_id=:rid"), {"rid": run_id}).fetchone()
        if run is None:
            raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
    where = ["run_id = :rid"]
    params: dict[str, Any] = {"rid": run_id}
    if after_id is not None:
        where.append("id > :after_id")
        params["after_id"] = after_id
    if event_type:
        types = [t for t in event_type.split(",") if t]
        where.append(f"event_type IN ({','.join(':t' + str(i) for i in range(len(types)))})")
        for i, t in enumerate(types):
            params[f"t{i}"] = t
    if node_id:
        where.append("node_id = :node_id")
        params["node_id"] = node_id
    clause = " WHERE " + " AND ".join(where)
    with db.read() as conn:
        rows = conn.execute(
            text(f"SELECT * FROM execution_events{clause} ORDER BY id ASC LIMIT :limit + 1"),
            {**params, "limit": limit},
        ).fetchall()
    items = [{
        "id": r._mapping["id"], "run_id": r._mapping["run_id"],
        "event_type": r._mapping["event_type"], "node_id": r._mapping["node_id"],
        "data": json_loads(r._mapping.get("event_data_json"), None),
        "created_at": ts_to_iso(r._mapping.get("created_at")),
    } for r in rows[:limit]]
    has_more = len(rows) > limit
    return {"items": items, "next_after_id": items[-1]["id"] if items else None, "has_more": has_more}


def list_global_events(db: DatabaseBackend, *, after_id: Optional[int] = None, event_type: Optional[str] = None,
                       run_id: Optional[str] = None, task_id: Optional[str] = None,
                       since: Optional[float] = None, limit: int = 100) -> dict:
    where = []
    params: dict[str, Any] = {}
    if after_id is not None:
        where.append("e.id > :after_id")
        params["after_id"] = after_id
    if event_type:
        types = [t for t in event_type.split(",") if t]
        where.append(f"e.event_type IN ({','.join(':t' + str(i) for i in range(len(types)))})")
        for i, t in enumerate(types):
            params[f"t{i}"] = t
    if run_id:
        where.append("e.run_id = :run_id")
        params["run_id"] = run_id
    if task_id:
        where.append("r.task_id = :task_id")
        params["task_id"] = task_id
    if since is not None:
        where.append("e.created_at >= :since")
        params["since"] = since
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    sql = (
        f"SELECT e.id, e.run_id, r.task_id, r.task_version, e.event_type, e.node_id,"
        f" e.event_data_json, e.created_at FROM execution_events e JOIN runs r ON r.run_id = e.run_id{clause}"
        f" ORDER BY e.id ASC LIMIT :limit + 1"
    )
    with db.read() as conn:
        rows = conn.execute(text(sql), {**params, "limit": limit}).fetchall()
    items = [{
        "id": r._mapping["id"], "run_id": r._mapping["run_id"], "task_id": r._mapping["task_id"],
        "task_version": r._mapping["task_version"], "event_type": r._mapping["event_type"],
        "node_id": r._mapping["node_id"], "data": json_loads(r._mapping.get("event_data_json"), None),
        "created_at": ts_to_iso(r._mapping.get("created_at")),
    } for r in rows[:limit]]
    has_more = len(rows) > limit
    return {"items": items, "next_after_id": items[-1]["id"] if items else None, "has_more": has_more}
