"""Observability: node logs and event feeds (document 08).

Node logs are best-effort, bounded, and redacted before persistence. Events are
the single durable source for polling feeds and SSE replay.
"""
from __future__ import annotations

import json
import asyncio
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


class ExecutionLogs:
    """One bounded buffer per invocation. Concurrent flushes preserve insertion order."""
    def __init__(self, service, job):
        self.service = service
        self.identity = job.execution_id, job.run_id, job.node_id
        self.pending = []
        self.lock = threading.Lock()
        self.writer = threading.Lock()
        self.stop = asyncio.Event()
        self.periodic = asyncio.create_task(self._periodic())

    def __call__(self, level, message, redaction=None):
        message = str(redact_value(message, redaction)) if redaction else str(message)
        with self.lock:
            if self.stop.is_set():
                return
            self.pending.append((level if level in LEVELS else "info", message, now_ts()))
            full = len(self.pending) >= 128
        if full:
            self.flush()

    def flush(self):
        with self.writer:
            with self.lock:
                batch, self.pending = self.pending, []
            if batch:
                self.service.write_batch(*self.identity, batch)

    async def _periodic(self):
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), 0.75)
            except asyncio.TimeoutError:
                await asyncio.to_thread(self.flush)

    async def close(self):
        self.stop.set()
        await self.periodic
        if self.pending:
            await asyncio.to_thread(self.flush)


class NodeLogService:
    """Worker-side node log writer with per-execution sequencing and byte caps."""

    def __init__(self, db: DatabaseBackend, settings: Any) -> None:
        self.db = db
        self.settings = settings

    def write(self, execution_id: str, run_id: str, node_id: str, level: str, message: str,
              redaction: Optional[set] = None) -> None:
        level = str(level).lower() if level in LEVELS else "info"
        if redaction:
            message = redact_value(message, redaction)
            message = str(message)
        self.write_batch(execution_id, run_id, node_id, [(level, message, now_ts())])

    def write_batch(self, execution_id, run_id, node_id, batch):
        try:
            self._flush(execution_id, run_id, node_id, batch)
        except Exception:  # noqa: BLE001 - logs are best-effort
            logger.exception("node log write failed for execution %s", execution_id)

    def _flush(self, execution_id, run_id, node_id, batch):
        with self.db.transaction() as conn:
            params = {"eid": execution_id, "rid": run_id, "marker": TRUNCATED_MARKER}
            usage = conn.execute(text(
                "SELECT used, last_seq, truncated FROM log_usage WHERE execution_id=:eid"), params).first()
            if usage is None:
                # Historical logs have no marker bit. Conservatively honor legacy markers.
                usage = conn.execute(text(
                    "SELECT coalesce(sum(length(CAST(message AS BLOB))),0) AS used,"
                    " coalesce(max(seq),0) AS last_seq, max(level='error' AND message=:marker) AS truncated"
                    " FROM node_logs WHERE execution_id=:eid"), params).one()
            if usage.truncated:
                return
            seq, used, truncated = usage.last_seq, usage.used, False
            rows = []
            for level, message, created in batch:
                seq += 1
                size = len(message.encode("utf-8"))
                truncated = used + size > self.settings.node_log_max_bytes
                if truncated:
                    level, message = "error", TRUNCATED_MARKER
                rows.append({"rid": run_id, "eid": execution_id, "nid": node_id, "seq": seq,
                             "level": level, "msg": message, "now": created})
                if truncated:
                    break
                used += size
            conn.execute(text(
                "INSERT INTO log_usage(execution_id,run_id,used,last_seq,truncated)"
                " VALUES(:eid,:rid,:used,:seq,:truncated) ON CONFLICT(execution_id) DO UPDATE SET"
                " used=excluded.used,last_seq=excluded.last_seq,truncated=excluded.truncated"),
                {**params, "used": used, "seq": seq, "truncated": truncated})
            conn.execute(
                text(
                    "INSERT INTO node_logs (run_id, execution_id, node_id, seq, level, message, created_at)"
                    " VALUES (:rid, :eid, :nid, :seq, :level, :msg, :now)"
                ),
                rows,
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
