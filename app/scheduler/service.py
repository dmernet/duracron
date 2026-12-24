"""Cron Schedule service and scheduler loop (spec 9.4, 11.5, 10.5)."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.core.errors import (
    CONCURRENCY_LIMIT_EXCEEDED,
    SCHEDULE_INVALID,
    SCHEDULE_INVALID_CRON,
    SCHEDULE_NOT_FOUND,
    TASK_VALIDATION_ERROR,
    EngineError,
)
from app.core.logging import get_logger, kv
from app.core.utils import json_dumps, json_loads, new_id, now_ts, sha256_hex, ts_to_iso
from app.storage.database import DatabaseBackend
from app.task_engine.schema import validate_schema
from app.audit import record_audit as _record_audit

logger = get_logger("scheduler")

MISFIRE_POLICIES = {"skip", "run_once"}
OVERLAP_POLICIES = {"skip", "allow"}
_SCHEDULE_FIELDS = {
    "name", "cron_expression", "timezone", "task_id", "task_version", "input",
    "enabled", "misfire_policy", "overlap_policy",
}


def _check_revision(if_match: Optional[int], current: int, resource_type: str, resource_id: str) -> None:
    from app.core.errors import REVISION_CONFLICT

    if if_match is not None and if_match != current:
        raise EngineError(
            REVISION_CONFLICT,
            "If-Match revision does not match the current resource revision",
            details={
                "resource_type": resource_type, "resource_id": resource_id,
                "expected_revision": if_match, "current_revision": current,
            },
        )


def _tz(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def compute_next_fire(cron_expression: str, tz_name: str, after_ts: float) -> float:
    from croniter import croniter

    tz = _tz(tz_name)
    base = datetime.fromtimestamp(float(after_ts), tz=tz)
    nxt = croniter(cron_expression, base).get_next(datetime)
    if nxt.tzinfo is None:
        nxt = nxt.replace(tzinfo=tz)
    ts = nxt.timestamp()
    if ts <= after_ts:
        ts = compute_next_fire(cron_expression, tz_name, ts + 1.0) if ts > after_ts - 2 else after_ts + 1.0
    return ts


def validate_cron(cron_expression: Any) -> str:
    if not isinstance(cron_expression, str) or not cron_expression.strip():
        raise EngineError(SCHEDULE_INVALID_CRON, "cron_expression must be a non-empty string",
                          details=[{"field": "cron_expression"}])
    expr = cron_expression.strip()
    try:
        from croniter import croniter
        base = datetime.now(tz=_tz("UTC"))
        croniter(expr, base).get_next(datetime)
    except Exception as exc:  # noqa: BLE001
        raise EngineError(SCHEDULE_INVALID_CRON, f"Invalid cron expression: {exc}",
                          details=[{"field": "cron_expression", "cron_expression": expr}])
    return expr


def _schedule_from_row(row: Any) -> dict:
    m = dict(row._mapping) if hasattr(row, "_mapping") else dict(row)
    return {
        "schedule_id": m["schedule_id"],
        "name": m["name"],
        "cron_expression": m["cron_expression"],
        "timezone": m["timezone"],
        "task_id": m["task_id"],
        "task_version": m["task_version"],
        "input": json_loads(m.get("input_json"), {}) or {},
        "enabled": bool(int(m.get("enabled") or 0)),
        "misfire_policy": m["misfire_policy"],
        "overlap_policy": m["overlap_policy"],
        "revision": m.get("revision", 1),
        "created_by": m.get("created_by"),
        "updated_by": m.get("updated_by"),
        "last_fire_at": ts_to_iso(m.get("last_fire_at")),
        "next_fire_at": ts_to_iso(m.get("next_fire_at")),
        "created_at": ts_to_iso(m.get("created_at")),
        "updated_at": ts_to_iso(m.get("updated_at")),
    }


class ScheduleService:
    def __init__(self, db: DatabaseBackend, settings: Settings, backend: Any, task_service: Any, run_service: Any) -> None:
        self.db = db
        self.settings = settings
        self.backend = backend
        self.task_service = task_service
        self.run_service = run_service
        self._task: Optional[asyncio.Task] = None
        self._stop: Optional[asyncio.Event] = None
        self.started = False
        self.tick_count = 0
        self.last_tick_at: Optional[float] = None

    # ------------------------------------------------------------------
    # validation
    # ------------------------------------------------------------------
    def _validate_payload(self, data: dict, *, existing: Optional[dict] = None) -> dict:
        if not isinstance(data, dict):
            raise EngineError(SCHEDULE_INVALID, "Schedule payload must be an object", details=[])
        unknown = sorted(set(data.keys()) - _SCHEDULE_FIELDS)
        if unknown:
            raise EngineError(
                SCHEDULE_INVALID,
                f"Unknown schedule field(s): {', '.join(unknown)}",
                details=[{"field": k, "code": "UNKNOWN_FIELD"} for k in unknown],
            )
        merged = dict(existing or {})
        merged.update(data)
        errors: list[dict] = []
        name = merged.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append({"field": "name", "code": "REQUIRED", "message": "name is required"})
        cron_expr = None
        try:
            cron_expr = validate_cron(merged.get("cron_expression"))
        except EngineError as exc:
            raise exc
        tz_name = merged.get("timezone") or "UTC"
        if not isinstance(tz_name, str):
            raise EngineError(SCHEDULE_INVALID, "timezone must be a string", details=[{"field": "timezone"}])
        try:
            _tz(tz_name)
        except Exception:  # noqa: BLE001
            raise EngineError(SCHEDULE_INVALID, f"Unknown timezone: {tz_name}",
                              details=[{"field": "timezone", "timezone": tz_name}])
        for f in ("task_id", "task_version"):
            if not isinstance(merged.get(f), str) or not merged.get(f):
                errors.append({"field": f, "code": "REQUIRED", "message": f"{f} is required"})
        enabled = merged.get("enabled", True)
        if not isinstance(enabled, bool):
            errors.append({"field": "enabled", "code": "INVALID", "message": "enabled must be a boolean"})
        misfire_policy = merged.get("misfire_policy") or "skip"
        if misfire_policy not in MISFIRE_POLICIES:
            errors.append({"field": "misfire_policy", "code": "INVALID",
                           "message": f"misfire_policy must be one of {sorted(MISFIRE_POLICIES)}"})
        overlap_policy = merged.get("overlap_policy") or "skip"
        if overlap_policy not in OVERLAP_POLICIES:
            errors.append({"field": "overlap_policy", "code": "INVALID",
                           "message": f"overlap_policy must be one of {sorted(OVERLAP_POLICIES)}"})
        input_data = merged.get("input")
        if input_data is None:
            input_data = {}
        if not isinstance(input_data, dict):
            errors.append({"field": "input", "code": "INVALID", "message": "input must be an object"})
        from app.references import forbidden_artifact_findings, forbidden_secret_findings

        for f in forbidden_secret_findings(merged, "schedule"):
            errors.append({"field": f["field"], "code": f["code"], "message": f["message"]})
        for f in forbidden_artifact_findings(merged, "schedule"):
            errors.append({"field": f["field"], "code": f["code"], "message": f["message"]})
        if errors:
            raise EngineError(SCHEDULE_INVALID, "Schedule definition is invalid", details=errors)
        return {
            "name": name.strip(),
            "cron_expression": cron_expr,
            "timezone": tz_name,
            "task_id": merged["task_id"],
            "task_version": merged["task_version"],
            "input": input_data,
            "enabled": enabled,
            "misfire_policy": misfire_policy,
            "overlap_policy": overlap_policy,
        }

    def _check_task_binding(self, task_id: str, task_version: str, input_data: dict) -> None:
        _, defn = self.task_service.get_runnable_version(task_id, task_version, trigger_type="schedule")
        schema_errors = validate_schema(defn.input_schema, input_data)
        if schema_errors:
            raise EngineError(
                TASK_VALIDATION_ERROR,
                f"Schedule input does not match input_schema of {task_id}@{task_version}",
                details=[{"field": e, "code": "INPUT_SCHEMA_VIOLATION"} for e in schema_errors],
            )

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------
    def create_schedule(self, data: Any, *, actor: str = "anonymous", request_id: Optional[str] = None) -> dict:
        clean = self._validate_payload(data)
        self._check_task_binding(clean["task_id"], clean["task_version"], clean["input"])
        now = now_ts()
        next_fire = compute_next_fire(clean["cron_expression"], clean["timezone"], now) if clean["enabled"] else None
        schedule_id = new_id("sch_")
        with self.db.transaction() as conn:
            conn.execute(
                text(
                    "INSERT INTO schedules (schedule_id, name, cron_expression, timezone, task_id, task_version,"
                    " input_json, enabled, misfire_policy, overlap_policy, last_fire_at, next_fire_at,"
                    " created_at, updated_at, revision, created_by, updated_by)"
                    " VALUES (:sid, :name, :cron, :tz, :tid, :tver, :inp, :en, :mp, :op, NULL, :nf, :now, :now,"
                    " 1, :actor, :actor)"
                ),
                {"sid": schedule_id, "name": clean["name"], "cron": clean["cron_expression"],
                 "tz": clean["timezone"], "tid": clean["task_id"], "tver": clean["task_version"],
                 "inp": json_dumps(clean["input"]), "en": 1 if clean["enabled"] else 0,
                 "mp": clean["misfire_policy"], "op": clean["overlap_policy"], "nf": next_fire,
                 "now": now, "actor": actor},
            )
            _record_audit(conn, actor, request_id, "SCHEDULE_CREATE", "schedule", schedule_id)
            row = conn.execute(text("SELECT * FROM schedules WHERE schedule_id=:sid"), {"sid": schedule_id}).fetchone()
            return _schedule_from_row(row)

    def list_schedules(self, *, page: int = 1, page_size: int = 20, filters: Optional[dict] = None) -> dict:
        filters = filters or {}
        where: list[str] = []
        params: dict[str, Any] = {}
        if filters.get("task_id"):
            where.append("task_id = :task_id")
            params["task_id"] = filters["task_id"]
        if filters.get("enabled") is not None and filters.get("enabled") != "":
            ev = str(filters["enabled"]).lower() in ("1", "true", "yes")
            where.append("enabled = :enabled")
            params["enabled"] = 1 if ev else 0
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self.db.read() as conn:
            total = conn.execute(text(f"SELECT COUNT(*) AS c FROM schedules{clause}"), params).fetchone()._mapping["c"]
            rows = conn.execute(
                text(f"SELECT * FROM schedules{clause} ORDER BY created_at ASC, schedule_id ASC LIMIT :limit OFFSET :offset"),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
        return {"total": int(total), "page": page, "page_size": page_size,
                "items": [_schedule_from_row(r) for r in rows]}

    def _get_row(self, conn: Any, schedule_id: str) -> dict:
        row = conn.execute(text("SELECT * FROM schedules WHERE schedule_id=:sid"), {"sid": schedule_id}).fetchone()
        if row is None:
            raise EngineError(SCHEDULE_NOT_FOUND, f"Schedule not found: {schedule_id}",
                              details=[{"schedule_id": schedule_id}])
        return dict(row._mapping)

    def get_schedule(self, schedule_id: str) -> dict:
        with self.db.read() as conn:
            row = conn.execute(text("SELECT * FROM schedules WHERE schedule_id=:sid"), {"sid": schedule_id}).fetchone()
        if row is None:
            raise EngineError(SCHEDULE_NOT_FOUND, f"Schedule not found: {schedule_id}",
                              details=[{"schedule_id": schedule_id}])
        return _schedule_from_row(row)

    def update_schedule(self, schedule_id: str, data: Any, *, actor: str = "anonymous",
                        request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        if not isinstance(data, dict):
            raise EngineError(SCHEDULE_INVALID, "Schedule payload must be an object", details=[])
        with self.db.transaction() as conn:
            row = self._get_row(conn, schedule_id)
            _check_revision(if_match, row.get("revision", 1), "schedule", schedule_id)
            existing = _schedule_from_row(row)
            existing_for_merge = {
                "name": existing["name"], "cron_expression": existing["cron_expression"],
                "timezone": existing["timezone"], "task_id": existing["task_id"],
                "task_version": existing["task_version"], "input": existing["input"],
                "enabled": existing["enabled"], "misfire_policy": existing["misfire_policy"],
                "overlap_policy": existing["overlap_policy"],
            }
            clean = self._validate_payload(data, existing=existing_for_merge)
            if any(k in data for k in ("task_id", "task_version", "input")):
                self._check_task_binding(clean["task_id"], clean["task_version"], clean["input"])
            now = now_ts()
            was_enabled = bool(int(row["enabled"] or 0))
            timing_changed = (
                clean["cron_expression"] != existing["cron_expression"]
                or clean["timezone"] != existing["timezone"]
                or (clean["enabled"] and not was_enabled)
            )
            if not clean["enabled"]:
                next_fire = None
            elif timing_changed or row.get("next_fire_at") is None:
                next_fire = compute_next_fire(clean["cron_expression"], clean["timezone"], now)
            else:
                next_fire = row.get("next_fire_at")
            conn.execute(
                text(
                    "UPDATE schedules SET name=:name, cron_expression=:cron, timezone=:tz, task_id=:tid,"
                    " task_version=:tver, input_json=:inp, enabled=:en, misfire_policy=:mp, overlap_policy=:op,"
                    " next_fire_at=:nf, updated_at=:now, revision=revision+1, updated_by=:actor WHERE schedule_id=:sid"
                ),
                {"name": clean["name"], "cron": clean["cron_expression"], "tz": clean["timezone"],
                 "tid": clean["task_id"], "tver": clean["task_version"], "inp": json_dumps(clean["input"]),
                 "en": 1 if clean["enabled"] else 0, "mp": clean["misfire_policy"], "op": clean["overlap_policy"],
                 "nf": next_fire, "now": now, "sid": schedule_id, "actor": actor},
            )
            _record_audit(conn, actor, request_id, "SCHEDULE_UPDATE", "schedule", schedule_id)
            out = conn.execute(text("SELECT * FROM schedules WHERE schedule_id=:sid"), {"sid": schedule_id}).fetchone()
            return _schedule_from_row(out)

    def set_enabled(self, schedule_id: str, enabled: bool, *, actor: str = "anonymous",
                    request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        with self.db.transaction() as conn:
            row = self._get_row(conn, schedule_id)
            _check_revision(if_match, row.get("revision", 1), "schedule", schedule_id)
            now = now_ts()
            was_enabled = bool(int(row["enabled"] or 0))
            if was_enabled == enabled:
                return _schedule_from_row(row)
            if enabled:
                next_fire = row.get("next_fire_at")
                if (not was_enabled) or next_fire is None or float(next_fire) < now - 86400 * 366:
                    next_fire = compute_next_fire(row["cron_expression"], row["timezone"], now)
                conn.execute(
                    text("UPDATE schedules SET enabled=1, next_fire_at=:nf, updated_at=:now,"
                         " revision=revision+1, updated_by=:actor WHERE schedule_id=:sid"),
                    {"nf": next_fire, "now": now, "sid": schedule_id, "actor": actor},
                )
            else:
                conn.execute(
                    text("UPDATE schedules SET enabled=0, next_fire_at=NULL, updated_at=:now,"
                         " revision=revision+1, updated_by=:actor WHERE schedule_id=:sid"),
                    {"now": now, "sid": schedule_id, "actor": actor},
                )
            _record_audit(conn, actor, request_id, "SCHEDULE_ENABLE" if enabled else "SCHEDULE_DISABLE",
                          "schedule", schedule_id)
            out = conn.execute(text("SELECT * FROM schedules WHERE schedule_id=:sid"), {"sid": schedule_id}).fetchone()
            return _schedule_from_row(out)

    def delete_schedule(self, schedule_id: str, *, actor: str = "anonymous",
                        request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        with self.db.transaction() as conn:
            row = self._get_row(conn, schedule_id)
            if if_match is not None:
                _check_revision(if_match, row.get("revision", 1), "schedule", schedule_id)
            conn.execute(text("DELETE FROM schedules WHERE schedule_id=:sid"), {"sid": schedule_id})
            _record_audit(conn, actor, request_id, "SCHEDULE_DELETE", "schedule", schedule_id)
        return {"schedule_id": schedule_id, "deleted": True}

    # ------------------------------------------------------------------
    # scheduler logic
    # ------------------------------------------------------------------
    def _due_and_next(self, cron_expression: str, tz_name: str, scheduled_ts: float, now: float) -> tuple[list[float], float]:
        due: list[float] = []
        ts = float(scheduled_ts)
        guard = 0
        while ts <= now and guard < 1000:
            guard += 1
            due.append(ts)
            nxt = compute_next_fire(cron_expression, tz_name, ts)
            if nxt <= ts:
                nxt = ts + 1.0
            ts = nxt
        if not due:
            ts = compute_next_fire(cron_expression, tz_name, max(now, scheduled_ts))
        return due, ts

    def _has_active_run(self, schedule_id: str) -> bool:
        with self.db.read() as conn:
            row = conn.execute(
                text(
                    "SELECT 1 FROM runs WHERE trigger_source='schedule' AND trigger_ref=:sid"
                    " AND status IN ('pending', 'running', 'waiting', 'cancelling') LIMIT 1"
                ),
                {"sid": schedule_id},
            ).fetchone()
        return row is not None

    def _retry_for(self, schedule):
        # Preserve the selected occurrence across restart and misfire grace expiry.
        with self.db.read() as conn:
            row = conn.execute(text(
                "SELECT event_type, detail_json FROM scheduler_events WHERE schedule_id=:sid"
                " ORDER BY id DESC LIMIT 1"), {"sid": schedule["schedule_id"]}).first()
        if row and row.event_type == "SCHEDULE_RETRY":
            retry = json_loads(row.detail_json, {})
            if (retry.get("revision") == schedule["revision"]
                    and retry.get("due") == schedule["next_fire_at"]):
                return retry
        return None

    def _record_failure(self, schedule, fire, following, now, code, transient, prior):
        attempt = (prior or {}).get("attempt", 0) + 1
        detail = {"revision": schedule["revision"], "due": schedule["next_fire_at"],
                  "scheduled_fire_at": fire, "following": following, "attempt": attempt, "code": code}
        if code == CONCURRENCY_LIMIT_EXCEEDED:
            if prior and prior["code"] == code:
                return  # Keep the occurrence, without logging every poll.
            detail["retry_at"] = now
        elif transient:
            detail["retry_at"] = now + min(60, 2 ** min(attempt - 1, 6))
        with self.db.transaction() as conn:
            args = {"sid": schedule["schedule_id"], "rev": schedule["revision"],
                    "due": schedule["next_fire_at"], "now": now}
            if not transient:
                changed = conn.execute(text(
                    "UPDATE schedules SET enabled=0, revision=revision+1, updated_at=:now"
                    " WHERE schedule_id=:sid AND revision=:rev AND enabled=1 AND next_fire_at=:due"), args)
                if not changed.rowcount:
                    return
            conn.execute(text(
                "INSERT INTO scheduler_events (schedule_id,event_type,detail_json,created_at)"
                " VALUES (:sid,:kind,:detail,:now)"),
                dict(args, kind="SCHEDULE_RETRY" if transient else "SCHEDULE_DISABLED_ERROR",
                     detail=json_dumps(detail)))

    def tick(self) -> list[dict]:
        """Check due schedules and trigger Runs. Returns a list of fire results."""
        from app.runtime import QUEUE_PAUSED, SCHEDULER_PAUSED, get_flag

        if get_flag(self.db, SCHEDULER_PAUSED):
            return []
        queue_paused = get_flag(self.db, QUEUE_PAUSED)
        now = time.time()
        self.tick_count += 1
        self.last_tick_at = now
        fired: list[dict] = []
        with self.db.read() as conn:
            rows = conn.execute(
                text("SELECT * FROM schedules WHERE enabled=1 AND next_fire_at IS NOT NULL AND next_fire_at <= :now"
                     " ORDER BY next_fire_at ASC"),
                {"now": now},
            ).fetchall()
        for r in rows:
            sm = dict(r._mapping)
            sid = sm["schedule_id"]
            try:
                scheduled_ts = float(sm["next_fire_at"])
                due, next_ts = self._due_and_next(sm["cron_expression"], sm["timezone"], scheduled_ts, now)
                if not due:
                    due = [scheduled_ts]
                grace = max(0.0, float(self.settings.schedule_misfire_grace_seconds))
                misfired = (scheduled_ts < now - grace) or len(due) > 1
                fire_ts: Optional[float] = None
                skipped_reason: Optional[str] = None
                if not misfired:
                    fire_ts = due[0]
                elif sm["misfire_policy"] == "run_once":
                    fire_ts = due[-1]
                else:
                    skipped_reason = "misfire_skip"
                retry = self._retry_for(sm)
                if retry and not queue_paused:
                    if retry["retry_at"] > now:
                        continue
                    fire_ts, next_ts = retry["scheduled_fire_at"], retry["following"]
                    skipped_reason = None
                if fire_ts is not None and sm["overlap_policy"] == "skip" and self._has_active_run(sid):
                    fire_ts = None
                    skipped_reason = "overlap_skip"
                result: dict[str, Any] = {"schedule_id": sid, "scheduled_time": fire_ts,
                                          "skipped_reason": skipped_reason}
                if queue_paused:
                    # skip firing, advance next_fire_at, record scheduler event
                    self._skip_for_queue_pause(sid, scheduled_ts, next_ts, now)
                    fired.append({"schedule_id": sid, "scheduled_time": fire_ts,
                                  "skipped_reason": "queue_paused"})
                    continue
                if fire_ts is not None:
                    input_data = json_loads(sm.get("input_json"), {}) or {}
                    request_hash = sha256_hex(json_dumps({
                        "schedule_id": sid, "scheduled_time": fire_ts, "task_id": sm["task_id"],
                        "task_version": sm["task_version"], "input": input_data,
                    }))
                    try:
                        res = self.run_service.create_run_from_task(
                            sm["task_id"], sm["task_version"], input_data,
                            trigger_source="schedule", trigger_ref=sid,
                            idempotency_scope="schedule",
                            idempotency_key=f"{sid}:{int(fire_ts)}",
                            request_hash=request_hash,
                            enforce_concurrency_limit=True,
                        )
                        result["run_id"] = (res.get("run") or {}).get("run_id")
                        result["duplicate"] = bool(res.get("duplicate"))
                        fired.append(result)
                    except (EngineError, OperationalError) as exc:
                        if isinstance(exc, EngineError):
                            code = exc.code
                            transient = (exc.http_status >= 500 or exc.http_status in (408, 429)
                                         or code == CONCURRENCY_LIMIT_EXCEEDED)
                            result["error"] = exc.to_dict()
                        else:
                            code, transient = "DATABASE_UNAVAILABLE", True
                            result["error"] = {"code": code}
                        self._record_failure(sm, fire_ts, next_ts, now, code, transient, retry)
                        logger.warning("schedule %s failed (%s), retry=%s", sid, code, transient)
                        if code != CONCURRENCY_LIMIT_EXCEEDED:
                            fired.append(result)
                        continue
                else:
                    fired.append(result)
                with self.db.transaction() as conn:
                    conn.execute(
                        text(
                            "UPDATE schedules SET next_fire_at=:nf, last_fire_at=:lf, updated_at=:now"
                            " WHERE schedule_id=:sid AND next_fire_at=:old AND enabled=1"
                        ),
                        {"nf": next_ts, "lf": now, "now": now, "sid": sid, "old": scheduled_ts},
                    )
                logger.info("schedule tick %s", kv(result))
            except Exception:  # noqa: BLE001
                logger.exception("schedule %s tick failed", sid)
        return fired

    def _skip_for_queue_pause(self, sid: str, scheduled_ts: float, next_ts: float, now: float) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                text("UPDATE schedules SET next_fire_at=:nf, updated_at=:now"
                     " WHERE schedule_id=:sid AND next_fire_at=:old AND enabled=1"),
                {"nf": next_ts, "now": now, "sid": sid, "old": scheduled_ts},
            )
            conn.execute(
                text("INSERT INTO scheduler_events (schedule_id, event_type, detail_json, created_at)"
                     " VALUES (:sid, 'SCHEDULE_SKIPPED_QUEUE_PAUSED', :d, :now)"),
                {"sid": sid, "d": json_dumps({"scheduled_fire_at": int(scheduled_ts)}), "now": now},
            )

    # ------------------------------------------------------------------
    # async loop
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self.started:
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="schedule-service")
        self.started = True

    async def _loop(self) -> None:
        assert self._stop is not None
        interval = max(0.05, float(self.settings.scheduler_interval or 0.2))
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass
            if self._stop.is_set():
                break
            try:
                await asyncio.to_thread(self.tick)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("scheduler tick failed")

    async def stop(self) -> None:
        if not self.started:
            return
        assert self._stop is not None
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()
            self._task = None
        self.started = False

    def alive(self) -> bool:
        return self.started and self._task is not None and not self._task.done()
