"""Run Manager: creation (with frozen dependency snapshot), queries, cancellation."""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import text
from app.runs.waits import waiting_for

from app.core.config import Settings
from app.core.errors import (
    PAYLOAD_TOO_LARGE,
    RUN_NOT_FOUND,
    TASK_VALIDATION_ERROR,
    EngineError,
)
from app.core.utils import json_dumps, json_loads, sha256_hex, ts_to_iso
from app.execution.interface import RunSubmission
from app.storage.database import DatabaseBackend
from app.task_engine.schema import validate_schema


def validate_run_input(settings, input_data):
    if input_data is None:
        input_data = {}
    if not isinstance(input_data, dict):
        raise EngineError(
            TASK_VALIDATION_ERROR,
            "Run input must be a JSON object",
            details=[{"field": "input", "code": "INVALID_INPUT_TYPE",
                      "message": "input must be an object"}],
        )
    from app.core.utils import compact_json_bytes

    try:
        input_size = compact_json_bytes(input_data)
    except (TypeError, ValueError):
        raise EngineError(TASK_VALIDATION_ERROR, "Run input must be JSON serializable")
    if input_size > int(settings.max_inline_output_bytes):
        raise EngineError(
            PAYLOAD_TOO_LARGE,
            "Run input exceeds the inline payload budget",
            details=[{"size_bytes": input_size, "limit": settings.max_inline_output_bytes}],
        )
    return input_data


def validate_run_schema(defn, task_id, version, input_data):
    schema_errors = validate_schema(defn.input_schema, input_data)
    if schema_errors:
        raise EngineError(
            TASK_VALIDATION_ERROR,
            f"Run input does not match input_schema of {task_id}@{version}",
            details=[{"field": e, "code": "INPUT_SCHEMA_VIOLATION"} for e in schema_errors],
        )


def format_run(rd: Optional[dict]) -> Optional[dict]:
    if rd is None:
        return None
    d = dict(rd)
    for key in ("created_at", "started_at", "finished_at", "updated_at", "response_committed_at", "run_timeout_at"):
        if key in d:
            d[key] = ts_to_iso(d.get(key))
    return d


def format_node_execution(m: dict) -> dict:
    return {
        "execution_id": m["execution_id"],
        "run_id": m["run_id"],
        "node_id": m["node_id"],
        "node_type": m["node_type"],
        "scope_key": m["scope_key"],
        "status": m["status"],
        "attempt": int(m.get("attempt") or 0),
        "token_id": m.get("token_id"),
        "input": json_loads(m.get("input_json"), None),
        "output": json_loads(m.get("output_json"), None),
        "error": json_loads(m.get("error_json"), None),
        "created_at": ts_to_iso(m.get("created_at")),
        "started_at": ts_to_iso(m.get("started_at")),
        "completed_at": ts_to_iso(m.get("completed_at")),
    }


class RunService:
    def __init__(self, db: DatabaseBackend, settings: Settings, registry: Any, backend: Any, task_service: Any) -> None:
        self.db = db
        self.settings = settings
        self.registry = registry
        self.backend = backend
        self.task_service = task_service

    # ------------------------------------------------------------------
    # run creation
    # ------------------------------------------------------------------
    def create_run_from_task(
        self,
        task_id: str,
        version: str,
        input_data: Any = None,
        *,
        trigger_source: str = "api",
        trigger_ref: Optional[str] = None,
        idempotency_scope: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        request_hash: Optional[str] = None,
        enforce_concurrency_limit: bool = True,
        run_kind: str = "production",
        triggered_by: Optional[str] = None,
        rerun_of: Optional[str] = None,
        audit: Optional[tuple[str, Optional[str], str]] = None,
        occurrence=None,
    ) -> dict:
        input_data = validate_run_input(self.settings, input_data)
        tv, defn = self.task_service.get_runnable_version(task_id, version, trigger_type=trigger_source)
        validate_run_schema(defn, task_id, version, input_data)
        from app.execution.interface import definition_uses_live_streams, require_stream_capability
        if definition_uses_live_streams(defn):
            require_stream_capability(self.backend)
        if idempotency_scope == "api" and idempotency_key and request_hash is None:
            request_hash = sha256_hex(json_dumps({
                "task_id": task_id, "task_version": version, "input": input_data,
            }))
        snapshot = self.registry.build_dependency_snapshot(
            task_id, version, tv["definition_hash"], defn.method_refs()
        )
        submission = RunSubmission(
            task_id=task_id,
            task_version=version,
            trigger_source=trigger_source,
            trigger_ref=trigger_ref,
            input=input_data,
            definition=defn,
            definition_hash=tv["definition_hash"],
            dependency_snapshot=snapshot,
            idempotency_scope=idempotency_scope,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            enforce_concurrency_limit=enforce_concurrency_limit,
            task_max_concurrent_runs=defn.settings.get("max_concurrent_runs"),
            run_kind=run_kind,
            triggered_by=triggered_by or "anonymous",
            rerun_of=rerun_of, audit=audit, occurrence=occurrence,
        )
        result = self.backend.submit_run(submission)
        result["run"] = format_run(result.get("run"))
        return result

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def get_run(self, run_id: str) -> dict:
        rd = format_run(self.backend.get_run_status(run_id))  # type: ignore[return-value]
        if rd is not None:
            if rd.get("response_body_mode") in ("stream","sse"):
                with self.db.read() as conn:
                    summary = conn.execute(text("SELECT mode,stream_id,state,byte_count,event_count,last_seq,opened_at,closed_at,expires_at,error_code FROM stream_sessions WHERE run_id=:r"),{"r":run_id}).mappings().first()
                    rd["stream"] = dict(summary) if summary else None
            wf = self._waiting_for(run_id)
            rd["waiting_for"] = wf
            rd["waiting_reason"] = wf[0]["kind"] if wf else None
        return rd

    def _waiting_for(self, run_id: str) -> list:
        with self.db.read() as conn:
            return waiting_for(conn, [run_id])[run_id]

    def _run_exists(self, conn: Any, run_id: str) -> bool:
        row = conn.execute(text("SELECT 1 FROM runs WHERE run_id=:rid"), {"rid": run_id}).fetchone()
        return row is not None

    def list_runs(self, *, page: int = 1, page_size: int = 20, filters: Optional[dict] = None) -> dict:
        filters = filters or {}
        where: list[str] = []
        params: dict[str, Any] = {}
        for field, column in (
            ("status", "status"),
            ("task_id", "task_id"),
            ("task_version", "task_version"),
            ("parent_run_id", "parent_run_id"),
            ("trigger_source", "trigger_source"),
            ("run_id", "run_id"),
        ):
            if filters.get(field):
                where.append(f"{column} = :{field}")
                params[field] = filters[field]
        # document 11: run_kind filter (default production)
        run_kind = filters.get("run_kind", "production")
        if run_kind != "all":
            where.append("run_kind = :run_kind")
            params["run_kind"] = run_kind
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self.db.read() as conn:
            total = conn.execute(text(f"SELECT COUNT(*) AS c FROM runs{clause}"), params).fetchone()._mapping["c"]
            rows = conn.execute(
                text(f"SELECT * FROM runs{clause} ORDER BY created_at DESC, run_id DESC LIMIT :limit OFFSET :offset"),
                {**params, "limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
            waits = waiting_for(conn, [row.run_id for row in rows])
        from app.execution.builtin.backend import run_row_to_dict

        items = [format_run(run_row_to_dict(r)) for r in rows]
        for item in items:
            group = waits[item["run_id"]]
            item.update(waiting_for=group, waiting_reason=group[0]["kind"] if group else None)
        return {"total": int(total), "page": page, "page_size": page_size, "items": items}

    def list_run_nodes(self, run_id: str, *, page: int = 1, page_size: int = 100) -> dict:
        with self.db.read() as conn:
            if not self._run_exists(conn, run_id):
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            total = conn.execute(
                text("SELECT COUNT(*) AS c FROM node_executions WHERE run_id=:rid"), {"rid": run_id}
            ).fetchone()._mapping["c"]
            rows = conn.execute(
                text(
                    "SELECT * FROM node_executions WHERE run_id=:rid"
                    " ORDER BY created_at ASC, execution_id ASC LIMIT :limit OFFSET :offset"
                ),
                {"rid": run_id, "limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
        items = [format_node_execution(dict(r._mapping)) for r in rows]
        active = {item["execution_id"]: item for item in items
                  if item["node_type"] == "loop" and item["status"] == "running"}
        if active:
            for scope in self.backend.get_execution_state(run_id).get("scopes", {}).values():
                if scope.get("type") == "loop" and scope.get("execution_id") in active:
                    active[scope["execution_id"]]["progress"] = {
                        key: scope.get(key) for key in ("mode", "phase", "count", "limit")
                    }
        return {"total": int(total), "page": page, "page_size": page_size, "items": items}

    def list_run_events(self, run_id: str, *, page: int = 1, page_size: int = 100) -> dict:
        with self.db.read() as conn:
            if not self._run_exists(conn, run_id):
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            total = conn.execute(
                text("SELECT COUNT(*) AS c FROM execution_events WHERE run_id=:rid"), {"rid": run_id}
            ).fetchone()._mapping["c"]
            rows = conn.execute(
                text(
                    "SELECT * FROM execution_events WHERE run_id=:rid"
                    " ORDER BY id ASC LIMIT :limit OFFSET :offset"
                ),
                {"rid": run_id, "limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
        items = [{
            "id": r._mapping["id"],
            "run_id": r._mapping["run_id"],
            "event_type": r._mapping["event_type"],
            "node_id": r._mapping["node_id"],
            "data": json_loads(r._mapping.get("event_data_json"), None),
            "created_at": ts_to_iso(r._mapping.get("created_at")),
        } for r in rows]
        return {"total": int(total), "page": page, "page_size": page_size, "items": items}

    def cancel_run(self, run_id: str, *, audit=None) -> dict:
        return format_run(self.backend.cancel_run(run_id, audit=audit))  # type: ignore[return-value]

    def resume_run(self, run_id: str, *, confirm_side_effect: bool = False, audit=None) -> dict:
        return format_run(self.backend.resume_run(run_id, allow_side_effect_retry=confirm_side_effect is True, audit=audit))  # type: ignore[return-value]

    def get_execution_state(self, run_id: str) -> dict:
        return self.backend.get_execution_state(run_id)
