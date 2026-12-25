"""Built-in Execution Backend: SQLite job queue + leases + fencing + checkpoints.

Implements the ``ExecutionBackend`` contract from ``app.execution.interface``
using the Engine SQLite database as the single source of truth. All state
transitions happen inside short ``BEGIN IMMEDIATE`` transactions (spec 10.6 /
12.3). No Python state is required for correctness: a fresh process can resume
any active Run from its checkpoint and job rows.
"""
from __future__ import annotations

from contextlib import contextmanager
from app.runtime import get_flag_tx, QUEUE_PAUSED

import time
from typing import Any, Optional

from sqlalchemy import text

from app.audit import record_audit
from app.execution.builtin import checkpoints
from app.core.config import Settings
from app.functions.registry import outside_transaction, frozen_value
from app.core.errors import (
    CONCURRENCY_LIMIT_EXCEEDED,
    FROZEN_PROVIDER_UNAVAILABLE,
    HTTP_RESPONSE_ALREADY_SENT,
    IDEMPOTENCY_CONFLICT,
    INTERNAL_ERROR,
    JOB_LEASE_LOST,
    NODE_EXECUTION_CONFLICT,
    RECOVERY_FAILED,
    RESPONSE_ALREADY_COMMITTED,
    RESPONSE_NODE_REQUIRES_HTTP_TRIGGER,
    RUN_ALREADY_TERMINAL,
    RUN_CANCELLED,
    RUN_NOT_FOUND,
    RUN_NOT_RESUMABLE,
    RUN_TIMEOUT,
    SIDE_EFFECT_UNCONFIRMED,
    TASK_VALIDATION_ERROR,
    TASK_VERSION_NOT_FOUND,
    TASK_VERSION_NOT_PUBLISHED,
    EngineError,
)
from app.core.logging import get_logger
from app.core.utils import json_dumps, json_loads, new_id, ts_to_iso
from app.execution.builtin.hooks import FlowHooks
from app.execution.interface import (
    ClaimedJob,
    CommitOutcome,
    ExecutionBackend,
    FailureInfo,
    RunSubmission,
)
from app.executor.engine import FlowEngine, new_execution_state
from app.storage.database import DatabaseBackend
from app.task_engine.parser import TaskDefinition, parse_definition
from app.task_engine.schema import validate_schema

logger = get_logger("execution")

FINAL_RUN_STATUSES = ("success", "failed", "cancelled")
CLAIMABLE_RUN_STATUSES = ("pending", "running", "waiting", "cancelling")
JSON_HEADERS = {"Content-Type": "application/json"}
NOTIFY_EVENT_TYPES = ("RUN_SUCCEEDED", "RUN_FAILED", "RUN_CANCELLED", "RUN_INTERRUPTED")
_UNSET = object()
_MISSING = object()


def _mapping(row: Any) -> dict:
    return dict(row._mapping)


def run_row_to_dict(row: Any) -> Optional[dict]:
    if row is None:
        return None
    m = _mapping(row) if hasattr(row, "_mapping") else dict(row)
    return {
        "run_id": m["run_id"],
        "task_id": m["task_id"],
        "task_version": m["task_version"],
        "definition_hash": m["definition_hash"],
        "trigger_source": m["trigger_source"],
        "trigger_ref": m.get("trigger_ref"),
        "status": m["status"],
        "parent_run_id": m.get("parent_run_id"),
        "subflow_depth": int(m.get("subflow_depth") or 0),
        "input": json_loads(m.get("input_json"), {}) or {},
        "output": json_loads(m.get("output_json"), None),
        "error": json_loads(m.get("error_json"), None),
        "dependency_snapshot": json_loads(m.get("dependency_snapshot_json"), {}) or {},
        "response_committed": bool(int(m.get("response_committed") or 0)),
        "response_source": m.get("response_source"),
        "response_status_code": m.get("response_status_code"),
        "response_headers": json_loads(m.get("response_headers_json"), None),
        "response_body": json_loads(m.get("response_body_json"), None), "response_body_mode": m.get("response_body_mode") or "json", "response_meta": json_loads(m.get("response_meta_json"), None),
        "response_committed_at": m.get("response_committed_at"),
        "idempotency_scope": m.get("idempotency_scope"),
        "idempotency_key": m.get("idempotency_key"),
        "cancel_requested": bool(int(m.get("cancel_requested") or 0)),
        "run_timeout_at": m.get("run_timeout_at"),
        "created_at": m.get("created_at"),
        "started_at": m.get("started_at"),
        "finished_at": m.get("finished_at"),
        "updated_at": m.get("updated_at"),
        "version": int(m.get("version") or 0),
        "run_kind": m.get("run_kind", "production"),
        "triggered_by": m.get("triggered_by", "anonymous"),
        "rerun_of": m.get("rerun_of"),
    }


def _map_failure_status(status: str) -> str:
    if status in ("timeout", "cancelled", "interrupted", "failed"):
        return status
    return "failed"


class _MissingDraft(Exception):
    """Carry the observed lease across rollback, without keeping the connection."""


class BuiltinExecutionBackend(ExecutionBackend):
    def __init__(self, db: DatabaseBackend, settings: Settings, registry: Any) -> None:
        self.db = db
        self.settings = settings
        self.registry = registry
        from app.streams import StreamService
        self.streams = StreamService(db, self._expire_stream_tx, settings.stream_limits)
        self.flow = FlowEngine(
            max_loop_iterations=settings.max_loop_iterations,
            max_subflow_depth=settings.max_subflow_depth,
            default_max_nodes_executed=settings.default_max_nodes_executed,
        )
        self._recovery_cursor = ""
        self.started = False
        self.notifier: Optional[Any] = None

    # ==================================================================
    # low level DB helpers (expect an open transaction connection)
    # ==================================================================
    def _get_run_row(self, conn: Any, run_id: str) -> Optional[Any]:
        return conn.execute(text("SELECT * FROM runs WHERE run_id = :rid"), {"rid": run_id}).fetchone()

    def _require_run(self, conn: Any, run_id: str) -> dict:
        row = self._get_run_row(conn, run_id)
        if row is None:
            raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
        return _mapping(row)

    def _event_tx(self, conn: Any, run_id: str, event_type: str, node_id: Optional[str], data: Any, now: float) -> None:
        conn.execute(
            text(
                "INSERT INTO execution_events (run_id, event_type, node_id, event_data_json, created_at)"
                " VALUES (:rid, :etype, :nid, :data, :now)"
            ),
            {
                "rid": run_id,
                "etype": event_type,
                "nid": node_id,
                "data": json_dumps(data) if data is not None else None,
                "now": now,
            },
        )
        if self.notifier is not None and event_type in NOTIFY_EVENT_TYPES:
            event_id = conn.execute(text("SELECT last_insert_rowid() AS i")).fetchone()._mapping["i"]
            self.notifier(conn, run_id, event_type, int(event_id), data, now)

    def _save_checkpoint_tx(self, conn: Any, run_id: str, state: dict, now: float) -> int:
        return checkpoints.save(conn, run_id, state, now, self.settings)

    def _load_state_tx(self, conn: Any, run_id: str) -> Optional[dict]:
        row = conn.execute(
            text(
                "SELECT execution_state_json FROM execution_checkpoints WHERE run_id = :rid"
                " ORDER BY checkpoint_version DESC LIMIT 1"
            ),
            {"rid": run_id},
        ).fetchone()
        if row is None:
            return None
        return checkpoints.decode(row._mapping["execution_state_json"])

    def _load_definition_tx(self, conn: Any, task_id: str, version: str) -> TaskDefinition:
        row = conn.execute(
            text("SELECT * FROM task_versions WHERE task_id = :tid AND version = :ver"),
            {"tid": task_id, "ver": version},
        ).fetchone()
        if row is None:
            raise EngineError(
                TASK_VERSION_NOT_FOUND,
                f"Task version not found: {task_id}@{version}",
                details=[{"task_id": task_id, "version": version}],
            )
        raw = json_loads(row._mapping["definition_json"], {}) or {}
        return parse_definition(raw)

    def _update_execution_tx(
        self,
        conn: Any,
        execution_id: str,
        *,
        status: Optional[str] = None,
        output: Any = _UNSET,
        error: Any = _UNSET,
        attempt: Optional[int] = None,
        completed_at: Any = _UNSET,
        clear_error: bool = False,
    ) -> None:
        sets: list[str] = []
        params: dict[str, Any] = {"eid": execution_id}
        if status is not None:
            sets.append("status = :status")
            params["status"] = status
        if output is not _UNSET:
            sets.append("output_json = :out")
            params["out"] = json_dumps(output) if output is not None else None
        if error is not _UNSET:
            sets.append("error_json = :err")
            params["err"] = json_dumps(error) if error is not None else None
        if clear_error:
            sets.append("error_json = NULL")
        if attempt is not None:
            sets.append("attempt = :attempt")
            params["attempt"] = int(attempt)
        if completed_at is not _UNSET:
            sets.append("completed_at = :completed")
            params["completed"] = completed_at
        if not sets:
            return
        conn.execute(text(f"UPDATE node_executions SET {', '.join(sets)} WHERE execution_id = :eid"), params)

    def _complete_job_tx(self, conn: Any, job_id: str, status: str, now: float, *, requeued_reason: Optional[str] = None) -> None:
        conn.execute(
            text(
                "UPDATE execution_jobs SET status = :st, locked_by = NULL, locked_until = NULL,"
                " requeued_reason = :reason, updated_at = :now WHERE job_id = :jid"
            ),
            {"st": status, "reason": requeued_reason, "now": now, "jid": job_id},
        )

    # ==================================================================
    # run context
    # ==================================================================
    def build_run_ctx(self, conn: Any, run_id: str, parent_run_id: Optional[str], input: Any, subflow_depth: int) -> dict:
        current = _mapping(self._get_run_row(conn,run_id))
        scheduled = current.get("scheduled_for")
        ancestors: list[str] = []
        cur = parent_run_id
        guard = 0
        while cur and guard < 1000:
            guard += 1
            row = self._get_run_row(conn, cur)
            if row is None:
                break
            m = _mapping(row)
            if m["task_id"] not in ancestors:
                ancestors.append(m["task_id"])
            cur = m.get("parent_run_id")
        return {
            "run_id": run_id,
            "parent_run_id": parent_run_id,
            "input": input if isinstance(input, dict) else {},
            "subflow_depth": int(subflow_depth or 0),
            "bindings":{f["function_id"]:f for f in json_loads(current.get("dependency_snapshot_json"),{}).get("functions",[])},
            "scheduled": scheduled,
            "run_start":current.get("started_at") or current["created_at"],
            "ancestor_task_ids": ancestors,
            "cancelled": lambda: bool(int(current.get("cancel_requested") or 0))
            or current.get("status") in ("cancelling", "cancelled"),
        }

    def _insert_run_row(
        self,
        conn: Any,
        *,
        run_id: str,
        task_id: str,
        task_version: str,
        definition_hash: str,
        trigger_source: str,
        trigger_ref: Optional[str],
        input: dict,
        parent_run_id: Optional[str],
        subflow_depth: int,
        dependency_snapshot: dict,
        idempotency_scope: Optional[str],
        idempotency_key: Optional[str],
        run_timeout_at: float,
        now: float,
        run_kind: str = "production",
        triggered_by: str = "anonymous",
        rerun_of: Optional[str] = None,
    ) -> None:
        conn.execute(
            text(
                "INSERT INTO runs (run_id, task_id, task_version, definition_hash, trigger_source, trigger_ref,"
                " status, parent_run_id, subflow_depth, input_json, dependency_snapshot_json, response_committed,"
                " idempotency_scope, idempotency_key, cancel_requested, run_timeout_at, created_at, updated_at, version,"
                " run_kind, triggered_by, rerun_of)"
                " VALUES (:rid, :tid, :tver, :dhash, :tsrc, :tref, 'pending', :parent, :depth, :inp, :snap, 0,"
                " :isco, :ikey, 0, :rto, :now, :now, 0, :kind, :tby, :rerun)"
            ),
            {
                "rid": run_id,
                "tid": task_id,
                "tver": task_version,
                "dhash": definition_hash,
                "tsrc": trigger_source,
                "tref": trigger_ref,
                "parent": parent_run_id,
                "depth": int(subflow_depth or 0),
                "inp": json_dumps(input),
                "snap": json_dumps(dependency_snapshot),
                "isco": idempotency_scope,
                "ikey": idempotency_key,
                "rto": run_timeout_at,
                "now": now,
                "kind": run_kind,
                "tby": triggered_by,
                "rerun": rerun_of,
            },
        )

    # ==================================================================
    # response helpers
    # ==================================================================
    def _commit_response_tx(
        self,
        conn: Any,
        run_id: str,
        *,
        source: str,
        status_code: int,
        headers: Optional[dict],
        body: Any,
        now: float,
        mode: str = "json",
        meta: Optional[dict] = None,
    ) -> bool:
        res = conn.execute(
            text(
                "UPDATE runs SET response_committed = 1, response_source = :src, response_status_code = :sc,"
                " response_headers_json = :h, response_body_mode=:mode, response_meta_json=:meta, response_body_json = :b, response_committed_at = :now,"
                " updated_at = :now, version = version + 1 WHERE run_id = :rid AND response_committed = 0"
            ),
            {
                "src": source,
                "sc": int(status_code),
                "h": json_dumps(headers if headers is not None else JSON_HEADERS),
                "b": json_dumps(body), "mode": mode, "meta": json_dumps(meta),
                "now": now,
                "rid": run_id,
            },
        )
        if not res.rowcount:
            return False
        conn.execute(
            text(
                "UPDATE idempotency_keys SET response_status_code = :sc, response_headers_json = :h,"
                " response_body_mode=:mode, response_meta_json=:meta, response_body_json = :b WHERE run_id = :rid"
            ),
            {
                "sc": int(status_code),
                "h": json_dumps(headers if headers is not None else JSON_HEADERS),
                "b": json_dumps(body), "mode": mode, "meta": json_dumps(meta),
                "rid": run_id,
            },
        )
        self._event_tx(
            conn, run_id, "RESPONSE_COMMITTED", None,
            {"source": source, "status_code": int(status_code)}, now,
        )
        return True

    def _default_response_for_terminal_tx(self, conn: Any, rm: dict, status: str, now: float) -> None:
        if rm["trigger_source"] != "webhook" or int(rm.get("response_committed") or 0):
            return
        config = conn.execute(text("SELECT config_json FROM routes WHERE route_id=:id"),
                              {"id": rm["trigger_ref"]}).scalar()
        kind = "success" if status == "success" else "error"
        entry = (json_loads(config, {}) or {}).get("default_responses", {}).get(kind)
        if entry and self._route_default(conn, rm["run_id"], "default_" + kind, entry, now):
            return
        if status == "success":
            self._commit_response_tx(
                conn, rm["run_id"], source="default_success",
                status_code=self.settings.default_response_status, headers=JSON_HEADERS,
                body=self.settings.default_response_body, now=now,
            )
        else:
            self._commit_response_tx(
                conn, rm["run_id"], source="default_error",
                status_code=self.settings.default_error_status, headers=JSON_HEADERS,
                body=self.settings.default_error_body, now=now,
            )

    # ==================================================================
    # execution core: drain subflows -> finalize / status update
    # ==================================================================
    @staticmethod
    def _find_waiting_subflow_scope(state: dict, child_run_id: str) -> Optional[str]:
        for sid, scope in (state.get("scopes") or {}).items():
            if isinstance(scope, dict) and scope.get("type") == "subflow" and scope.get("status") == "waiting":
                if scope.get("child_run_id") == child_run_id:
                    return sid
        return None

    def _drain_subflows_tx(self, conn: Any, state: dict, defn: TaskDefinition, hooks: FlowHooks, run_ctx: dict) -> bool:
        any_progress = False
        guard = 0
        while guard < 1000:
            guard += 1
            if state.get("terminal") is not None:
                break
            progress = False
            for sid, scope in list((state.get("scopes") or {}).items()):
                if not isinstance(scope, dict) or scope.get("type") != "subflow" or scope.get("status") != "waiting":
                    continue
                child_run_id = scope.get("child_run_id")
                if not child_run_id:
                    continue
                crow = self._get_run_row(conn, child_run_id)
                if crow is None:
                    continue
                cm = _mapping(crow)
                if cm["status"] not in FINAL_RUN_STATUSES:
                    continue
                ok = self.flow.complete_subflow(
                    defn, state, sid,
                    child_status=cm["status"],
                    child_output=json_loads(cm.get("output_json"), None),
                    child_error=json_loads(cm.get("error_json"), None),
                    child_run_id=child_run_id,
                    hooks=hooks,
                    run_ctx=run_ctx,
                )
                if ok:
                    progress = True
                    any_progress = True
            if not progress:
                break
        return any_progress

    def after_advance(
        self, conn: Any, run_id: str, state: dict, defn: TaskDefinition,
        hooks: FlowHooks, run_ctx: dict, now: float,
    ) -> Optional[Any]:
        run_row = self._get_run_row(conn, run_id)
        if run_row is None or run_row.status in FINAL_RUN_STATUSES:
            return run_row
        rm = _mapping(run_row)
        # A child may have completed synchronously during submission.
        if not rm["cancel_requested"]:
            self._drain_subflows_tx(conn, state, defn, hooks, run_ctx)

        # 2) terminal state from the flow engine
        if state.get("terminal") is not None:
            self.finalize_run_tx(conn, rm, state, now)
            return self._get_run_row(conn, run_id)

        running = conn.execute(
            text("SELECT COUNT(*) AS c FROM execution_jobs WHERE run_id = :rid AND status = 'running'"),
            {"rid": run_id},
        ).fetchone()._mapping["c"]
        pending = conn.execute(
            text("SELECT COUNT(*) AS c FROM execution_jobs WHERE run_id = :rid AND status = 'pending'"),
            {"rid": run_id},
        ).fetchone()._mapping["c"]
        cancel_req = bool(int(rm.get("cancel_requested") or 0)) or rm["status"] == "cancelling"

        if cancel_req:
            if int(running) == 0:
                self._cancel_pending_jobs_tx(conn, run_id, now, reason="run_cancelled")
                self._finalize_cancelled_tx(conn, rm, state, now)
                return self._get_run_row(conn, run_id)
            new_status = "cancelling"
        elif int(running) > 0 or int(pending) > 0:
            new_status = "running"
        else:
            new_status = "waiting"

        conn.execute(
            text(
                "UPDATE runs SET status = :st, updated_at = :now, started_at = COALESCE(started_at, :now),"
                " version = version + 1 WHERE run_id = :rid"
            ),
            {"st": new_status, "now": now, "rid": run_id},
        )
        self._save_checkpoint_tx(conn, run_id, state, now)
        return self._get_run_row(conn, run_id)

    def _seal_run_tx(self, conn, run_id, state, now):
        """Close outstanding work and save the terminal snapshot in the same transaction."""
        terminal = state["terminal"]
        if terminal.get("status") in ("success","failed","cancelled"):
            from app.core.workdirs import after_commit
            after_commit(conn,run_id)
        error = terminal.get("error") or {}
        status = "timeout" if error.get("code") == RUN_TIMEOUT else "cancelled"
        if error.get("code") == "STREAM_INTERRUPTED":
            status = "interrupted"
        elif error.get("code") in ("STREAM_IDLE_TIMEOUT", "STREAM_DEADLINE", "STREAM_BACKPRESSURE_TIMEOUT"):
            status = "timeout"
        params = {"rid": run_id, "now": now, "status": status,
                  "err": json_dumps(error or {"code": RUN_CANCELLED, "message": "Run ended"})}
        conn.execute(text(
            "UPDATE execution_jobs SET status='cancelled', locked_by=NULL, locked_until=NULL,"
            " lease_version=lease_version+1, updated_at=:now WHERE run_id=:rid"
            " AND status IN ('pending','running')"), params)
        conn.execute(text(
            "UPDATE node_executions SET status=:status, completed_at=:now, error_json=:err,"
            " wait_kind=NULL, wait_signal_name=NULL, wait_deadline_at=NULL"
            " WHERE run_id=:rid AND status IN ('pending','running','waiting')"), params)
        for scope in state.get("scopes", {}).values():
            if scope.get("status") == "waiting":
                scope["status"] = status
            scope.get("pending", []).clear()
        # Control nodes from legacy snapshots may still say running after a
        # successful join. Use the committed execution rows as authority.
        executions = state.get("executions", {})
        if any(info.get("status") in ("pending", "running", "waiting") for info in executions.values()):
            for eid, actual in conn.execute(text(
                "SELECT execution_id,status FROM node_executions WHERE run_id=:rid"), params):
                if eid in executions:
                    executions[eid]["status"] = actual
        for token in state.get("tokens", {}).values():
            if token.get("status", "").startswith("waiting"):
                token.update(status=status, waiting_execution_id=None, waiting_scope_id=None)
        self._save_checkpoint_tx(conn, run_id, state, now)

    def _expire_stream_tx(self, conn, rid, reason, now):
        original = self._get_run_row(conn, rid)
        run = _mapping(original) if original else {}
        if run.get("status") == "cancelling" or run.get("cancel_requested"):
            state = self._load_state_tx(conn, rid) or new_execution_state(rid)
            self._finalize_cancelled_tx(conn, run, state, now)
            return
        interrupted = reason == "STREAM_INTERRUPTED"
        self.streams.finish(conn, rid, "INTERRUPTED" if interrupted else "TIMED_OUT", now, reason)
        if run.get("status") not in ("pending", "running", "waiting", "cancelling"):
            return
        state = self._load_state_tx(conn, rid) or new_execution_state(rid)
        error = {"code": reason, "message": reason}
        if not interrupted:
            state["terminal"] = {"status": "failed", "error": error}
            self.finalize_run_tx(conn, run, state, now)
            return
        conn.execute(text(
            "UPDATE runs SET status='interrupted', error_json=:error, updated_at=:now,"
            " version=version+1 WHERE run_id=:rid"),
            {"error": json_dumps(error), "now": now, "rid": rid})
        state["terminal"] = {"status": "interrupted", "error": error}
        self._seal_run_tx(conn, rid, state, now)
        self._event_tx(conn, rid, "RUN_INTERRUPTED", None, {"error": error}, now)

    def finalize_run_tx(self, conn: Any, rm: dict, state: dict, now: float) -> None:
        run_id = rm["run_id"]
        term = state.get("terminal") or {}
        term_status = term.get("status") or "failed"
        output = term.get("output")
        error = term.get("error")
        if term_status == "success":
            status = "success"
            error = None
            if output is None:
                output = {}
        else:
            status = "failed"
            output = None
            if not isinstance(error, dict):
                error = {"code": INTERNAL_ERROR, "message": "run failed without error details", "details": []}
        conn.execute(
            text(
                "UPDATE runs SET status = :st, output_json = :out, error_json = :err, finished_at = :now,"
                " updated_at = :now, started_at = COALESCE(started_at, :now), version = version + 1"
                " WHERE run_id = :rid"
            ),
            {
                "st": status,
                "out": json_dumps(output) if output is not None else None,
                "err": json_dumps(error) if error is not None else None,
                "now": now,
                "rid": run_id,
            },
        )
        self.streams.finish(conn,run_id,"COMPLETED" if status=="success" else "FAILED",now,
                            None if status=="success" else "STREAM_PRODUCER_FAILED")
        self._default_response_for_terminal_tx(conn, rm, status, now)
        self._seal_run_tx(conn, run_id, state, now)
        if status == "success":
            self._event_tx(conn, run_id, "RUN_SUCCEEDED", None, {"status": status}, now)
        else:
            self._event_tx(conn, run_id, "RUN_FAILED", None, {"status": status, "error": error}, now)
        updated = self._get_run_row(conn, run_id)
        if updated is not None:
            um = _mapping(updated)
            if um.get("parent_run_id"):
                self.propagate_child_terminal(conn, um, state, now)

    def propagate_child_terminal(self, conn: Any, child_row: dict, child_state: dict, now: float) -> None:
        parent_id = child_row.get("parent_run_id")
        if not parent_id or child_row["status"] not in FINAL_RUN_STATUSES:
            return
        prow = self._get_run_row(conn, parent_id)
        if prow is None:
            return
        pm = _mapping(prow)
        if pm["status"] in FINAL_RUN_STATUSES or pm["status"] in ("interrupted", "cancelling"):
            return
        pstate = self._load_state_tx(conn, parent_id)
        if pstate is None:
            return
        sid = self._find_waiting_subflow_scope(pstate, child_row["run_id"])
        if sid is None:
            return
        pdefn = self._run_definition_tx(conn, pm)
        prun_ctx = self.build_run_ctx(
            conn, parent_id, pm.get("parent_run_id"),
            json_loads(pm.get("input_json"), {}) or {}, int(pm.get("subflow_depth") or 0),
        )
        hooks = FlowHooks(self, conn, parent_id, pstate)
        ok = self.flow.complete_subflow(
            pdefn, pstate, sid,
            child_status=child_row["status"],
            child_output=json_loads(child_row.get("output_json"), None),
            child_error=json_loads(child_row.get("error_json"), None),
            child_run_id=child_row["run_id"],
            hooks=hooks,
            run_ctx=prun_ctx,
        )
        if ok:
            self.after_advance(conn, parent_id, pstate, pdefn, hooks, prun_ctx, now)

    # ==================================================================
    # cancellation / timeout helpers
    # ==================================================================
    def _cancel_pending_jobs_tx(self, conn: Any, run_id: str, now: float, *, reason: str) -> None:
        rows = conn.execute(
            text("SELECT * FROM execution_jobs WHERE run_id = :rid AND status = 'pending'"), {"rid": run_id}
        ).fetchall()
        err = {"code": RUN_CANCELLED, "message": "Run was cancelled", "details": [{"run_id": run_id}]}
        for r in rows:
            j = _mapping(r)
            conn.execute(
                text(
                    "UPDATE execution_jobs SET status = 'cancelled', locked_by = NULL, locked_until = NULL,"
                    " requeued_reason = :reason, updated_at = :now WHERE job_id = :jid AND status = 'pending'"
                ),
                {"reason": reason, "now": now, "jid": j["job_id"]},
            )
            conn.execute(
                text(
                    "UPDATE node_executions SET status = 'cancelled', error_json = :err,"
                    " completed_at = COALESCE(completed_at, :now) WHERE execution_id = :eid"
                    " AND status IN ('pending', 'running')"
                ),
                {"err": json_dumps(err), "now": now, "eid": j["execution_id"]},
            )
            self._event_tx(conn, run_id, "JOB_CANCELLED", j["node_id"],
                           {"job_id": j["job_id"], "execution_id": j["execution_id"], "reason": reason}, now)

    def _finalize_cancelled_tx(self, conn: Any, rm: dict, state: dict, now: float, *, notify_parent: bool = True) -> None:
        run_id = rm["run_id"]
        err = {"code": RUN_CANCELLED, "message": "Run was cancelled", "details": [{"run_id": run_id}]}
        state["cancel_requested"] = True
        state["terminal"] = {"status": "cancelled", "output": None, "error": err}
        conn.execute(
            text(
                "UPDATE runs SET status = 'cancelled', cancel_requested = 1, error_json = :err,"
                " finished_at = :now, updated_at = :now, started_at = COALESCE(started_at, :now),"
                " version = version + 1 WHERE run_id = :rid"
            ),
            {"err": json_dumps(err), "now": now, "rid": run_id},
        )
        fresh = self._get_run_row(conn, run_id)
        fm = _mapping(fresh) if fresh is not None else rm
        self.streams.finish(conn,run_id,"CANCELLED",now,"STREAM_CANCELLED")
        self._default_response_for_terminal_tx(conn, fm, "failed", now)
        self._seal_run_tx(conn, run_id, state, now)
        self._event_tx(conn, run_id, "RUN_CANCELLED", None, {"status": "cancelled"}, now)
        if notify_parent and fm.get("parent_run_id"):
            self.propagate_child_terminal(conn, fm, state, now)

    def _cancel_run_tx(self, conn: Any, rm: dict, now: float, *, notify_parent: bool = True) -> None:
        run_id = rm["run_id"]
        if rm["status"] in FINAL_RUN_STATUSES:
            return
        state = self._load_state_tx(conn, run_id) or new_execution_state(run_id)
        state["cancel_requested"] = True
        conn.execute(
            text(
                "UPDATE runs SET status = 'cancelling', cancel_requested = 1, updated_at = :now,"
                " version = version + 1 WHERE run_id = :rid AND status NOT IN ('success', 'failed', 'cancelled')"
            ),
            {"now": now, "rid": run_id},
        )
        self._event_tx(conn, run_id, "RUN_CANCELLING", None, {"run_id": run_id}, now)

        # cancel not-yet-claimed jobs
        self._cancel_pending_jobs_tx(conn, run_id, now, reason="run_cancelled")

        # Suspensions have completed jobs, even while siblings are still running.
        waiting = conn.execute(text(
            "SELECT execution_id FROM node_executions WHERE run_id=:rid AND status='waiting'"
        ), {"rid": run_id}).scalars().all()
        if waiting:
            conn.execute(text(
                "UPDATE node_executions SET status='cancelled', completed_at=:now, error_json=:err,"
                " wait_kind=NULL, wait_signal_name=NULL, wait_deadline_at=NULL"
                " WHERE run_id=:rid AND status='waiting'"
            ), {"now": now, "rid": run_id,
                "err": json_dumps({"code": RUN_CANCELLED, "message": "Run cancelled", "details": []})})
            for eid in waiting:
                if eid in state["executions"]:
                    state["executions"][eid]["status"] = "cancelled"
            for scope in state["scopes"].values():
                if scope.get("pending"):
                    scope["pending"] = [eid for eid in scope["pending"] if eid not in waiting]
            for token in state["tokens"].values():
                if token.get("waiting_execution_id") in waiting:
                    token.update(status="cancelled", waiting_execution_id=None)

        # mark subflow node executions for children we are about to cancel
        subflow_children: list[str] = []
        for scope in (state.get("scopes") or {}).values():
            if isinstance(scope, dict) and scope.get("type") == "subflow" and scope.get("status") == "waiting":
                if scope.get("child_run_id"):
                    subflow_children.append(scope["child_run_id"])
                    self._update_execution_tx(
                        conn, scope.get("execution_id"), status="cancelled",
                        error={"code": RUN_CANCELLED, "message": "parent run cancelled", "details": []},
                        completed_at=now,
                    )

        # recursively cancel active / interrupted child runs (without notifying back mid-flight)
        child_rows = conn.execute(
            text(
                "SELECT * FROM runs WHERE parent_run_id = :rid AND status IN"
                " ('pending', 'running', 'waiting', 'cancelling', 'interrupted')"
            ),
            {"rid": run_id},
        ).fetchall()
        for cr in child_rows:
            cm = _mapping(cr)
            self._cancel_run_tx(conn, cm, now, notify_parent=False)
        # any other child referenced by a waiting subflow scope but not yet listed (e.g. race)
        for cid in subflow_children:
            child_row = self._get_run_row(conn, cid)
            if child_row is not None:
                cm = _mapping(child_row)
                if cm["status"] in ("pending", "running", "waiting", "cancelling", "interrupted"):
                    self._cancel_run_tx(conn, cm, now, notify_parent=False)

        running = conn.execute(
            text("SELECT COUNT(*) AS c FROM execution_jobs WHERE run_id = :rid AND status = 'running'"),
            {"rid": run_id},
        ).fetchone()._mapping["c"]
        fresh = self._get_run_row(conn, run_id)
        fm = _mapping(fresh) if fresh is not None else rm
        if int(running) == 0:
            self._finalize_cancelled_tx(conn, fm, state, now, notify_parent=notify_parent)
        else:
            self._save_checkpoint_tx(conn, run_id, state, now)

    def _timeout_run_tx(self, conn: Any, rm: dict, now: float) -> dict:
        run_id = rm["run_id"]
        state = self._load_state_tx(conn, run_id) or new_execution_state(run_id)
        err = {
            "code": RUN_TIMEOUT,
            "message": "Run exceeded its configured timeout",
            "details": [{"run_id": run_id, "run_timeout_at": rm.get("run_timeout_at")}],
        }
        jobs = conn.execute(
            text("SELECT * FROM execution_jobs WHERE run_id = :rid AND status IN ('pending', 'running')"),
            {"rid": run_id},
        ).fetchall()
        for jr in jobs:
            j = _mapping(jr)
            new_lv = int(j["lease_version"]) + (1 if j["status"] == "running" else 0)
            conn.execute(
                text(
                    "UPDATE execution_jobs SET status = 'cancelled', locked_by = NULL, locked_until = NULL,"
                    " lease_version = :lv, requeued_reason = 'run_timeout', updated_at = :now WHERE job_id = :jid"
                ),
                {"lv": new_lv, "now": now, "jid": j["job_id"]},
            )
            conn.execute(
                text(
                    "UPDATE node_executions SET status = 'timeout', error_json = :err, completed_at = :now"
                    " WHERE execution_id = :eid AND status IN ('pending', 'running')"
                ),
                {"err": json_dumps(err), "now": now, "eid": j["execution_id"]},
            )
            self._event_tx(conn, run_id, "JOB_CANCELLED", j["node_id"],
                           {"job_id": j["job_id"], "execution_id": j["execution_id"], "reason": "run_timeout"}, now)
        # timeout pending subflow node executions and cancel their child runs
        for scope in list((state.get("scopes") or {}).values()):
            if isinstance(scope, dict) and scope.get("type") == "subflow" and scope.get("status") == "waiting":
                if scope.get("execution_id"):
                    self._update_execution_tx(conn, scope["execution_id"], status="timeout", error=err,
                                              output=None, completed_at=now)
        child_rows = conn.execute(
            text("SELECT * FROM runs WHERE parent_run_id = :rid AND status IN"
                 " ('pending', 'running', 'waiting', 'cancelling', 'interrupted')"),
            {"rid": run_id},
        ).fetchall()
        for cr in child_rows:
            self._cancel_run_tx(conn, _mapping(cr), now, notify_parent=False)
        state["cancel_requested"] = True
        state["terminal"] = {"status": "failed", "output": None, "error": err}
        conn.execute(
            text(
                "UPDATE runs SET status = 'failed', cancel_requested = 1, error_json = :err, output_json = NULL,"
                " finished_at = :now, updated_at = :now, started_at = COALESCE(started_at, :now),"
                " version = version + 1 WHERE run_id = :rid"
            ),
            {"err": json_dumps(err), "now": now, "rid": run_id},
        )
        self.streams.finish(conn,run_id,"TIMED_OUT",now,"STREAM_DEADLINE")
        self._default_response_for_terminal_tx(conn, rm, "failed", now)
        self._seal_run_tx(conn, run_id, state, now)
        self._event_tx(conn, run_id, "RUN_TIMEOUT", None, {"error": err}, now)
        self._event_tx(conn, run_id, "RUN_FAILED", None, {"status": "failed", "error": err}, now)
        updated = self._get_run_row(conn, run_id)
        if updated is not None:
            um = _mapping(updated)
            if um.get("parent_run_id"):
                self.propagate_child_terminal(conn, um, state, now)
        return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]

    # ==================================================================
    # ExecutionBackend: submit
    # ==================================================================
    @staticmethod
    def _verify_pins_tx(conn, snapshot):
        for pin in snapshot.get("methods", []):
            if pin.get("provider_type") == "plugin" and not conn.scalar(text(
                "SELECT 1 FROM method_registry WHERE method_id=:method_id AND version=:method_version"
                " AND provider_id=:provider_id AND provider_version=:provider_version AND status='available'"), pin):
                raise EngineError("METHOD_DISABLED", "Pinned method is unavailable")
        for pin in snapshot.get("functions", []):
            if pin.get("provider_type") == "plugin" and not conn.scalar(text(
                "SELECT 1 FROM plugin_versions WHERE plugin_id=:provider_id AND version=:provider_version"
                " AND status='enabled'"), pin):
                raise EngineError("FUNCTION_DISABLED", "Pinned function is unavailable", http_status=409)

    def _check_global_limit_tx(self, conn):
        cnt = conn.execute(
            text("SELECT COUNT(*) AS c FROM runs WHERE COALESCE(run_kind,'production')='production' AND status IN ('pending', 'running', 'waiting', 'cancelling')")
        ).fetchone()._mapping["c"]
        if int(cnt) >= self.settings.max_concurrent_runs:
            raise EngineError(
                CONCURRENCY_LIMIT_EXCEEDED,
                f"Maximum concurrent runs ({self.settings.max_concurrent_runs}) reached",
                details=[{"max_concurrent_runs": self.settings.max_concurrent_runs, "active_runs": int(cnt)}],
            )

    def _check_test_capacity_tx(self, conn):
        if get_flag_tx(conn, QUEUE_PAUSED):
            raise EngineError("QUEUE_PAUSED", "Queue is paused")
        active = conn.scalar(text(
            "SELECT COUNT(*) FROM runs WHERE run_kind='test'"
            " AND status IN ('pending','running','waiting','cancelling')"))
        active += getattr(self.db, "node_tests", 0)
        limit = self.settings.max_concurrent_test_runs
        if active >= limit:
            raise EngineError(CONCURRENCY_LIMIT_EXCEEDED, "Test run concurrency limit reached",
                              details={"limit_kind": "test", "limit": limit, "active_test_runs": active})

    @contextmanager
    def node_test_slot(self):
        # The same database mutex serializes admission and this in-memory counter.
        reserved = False
        try:
            with self.db.transaction() as conn:
                self._check_test_capacity_tx(conn)
                self.db.node_tests = getattr(self.db, "node_tests", 0) + 1
                reserved = True
            yield
        finally:
            if reserved:
                with self.db.transaction():
                    self.db.node_tests -= 1

    def _run_definition_tx(self, conn, run):
        if run.get("run_kind") != "test":
            return self._load_definition_tx(conn, run["task_id"], run["task_version"])
        pin = conn.execute(text("SELECT * FROM run_definitions WHERE run_id=:run_id"), run).first()
        if pin is None:
            # Legacy tests can only adopt the exact definition originally admitted.
            pin = conn.execute(text(
                "SELECT * FROM task_versions WHERE task_id=:task_id AND version=:task_version"
                " AND definition_hash=:definition_hash"), run).first()
            if pin is None:
                raise EngineError(TASK_VERSION_NOT_FOUND, "Original draft definition unavailable")
            self._pin_definition_tx(conn, run["run_id"], pin)
        return parse_definition(json_loads(pin.definition_json, {}))

    @staticmethod
    def _pin_definition_tx(conn, run_id, draft):
        conn.execute(text(
            "INSERT INTO run_definitions(run_id, definition_json, definition_hash, revision)"
            " VALUES (:rid, :definition_json, :definition_hash, :revision)"),
            {**draft._mapping, "rid": run_id})

    @outside_transaction
    def submit_run(self, submission: RunSubmission) -> dict:
        now = frozen_value("submission_time", time.time)
        with self.db.transaction() as conn:
            if submission.occurrence:
                skipped = submission.occurrence.advance(conn)
                if skipped:
                    return {"run": None, "duplicate": False, "skipped_reason": skipped}
            if submission.idempotency_scope and submission.idempotency_key:
                idem = conn.execute(
                    text("SELECT * FROM idempotency_keys WHERE scope = :s AND key = :k"),
                    {"s": submission.idempotency_scope, "k": submission.idempotency_key},
                ).fetchone()
                if idem is not None:
                    im = _mapping(idem)
                    if (im["request_hash"] or "") != (submission.request_hash or ""):
                        raise EngineError(
                            IDEMPOTENCY_CONFLICT,
                            "Idempotency-Key was already used with a different request payload",
                            details=[{"scope": im["scope"], "key": im["key"]}],
                        )
                    run_row = self._get_run_row(conn, im["run_id"]) if im.get("run_id") else None
                    return {
                        "run": run_row_to_dict(run_row) if run_row is not None else None,
                        "duplicate": True,
                        "idempotency": {
                            "scope": im["scope"],
                            "key": im["key"],
                            "request_hash": im["request_hash"],
                            "run_id": im.get("run_id"),
                            "response_status_code": im.get("response_status_code"),
                            "response_headers": json_loads(im.get("response_headers_json"), None),
                            "response_body": json_loads(im.get("response_body_json"), None), "response_body_mode": im.get("response_body_mode") or "json", "response_meta": json_loads(im.get("response_meta_json"), None),
                        },
                    }
            draft = None
            if submission.run_kind == "test":
                draft = conn.execute(text(
                    "SELECT * FROM task_versions WHERE task_id=:tid AND version=:ver AND status='draft'"
                    " AND definition_hash=:hash AND revision=:revision"),
                    {"tid": submission.task_id, "ver": submission.task_version,
                     "hash": submission.definition_hash, "revision": submission.draft_revision}).first()
                if draft is None:
                    raise EngineError("REVISION_CONFLICT", "Draft changed during validation")
                self._check_test_capacity_tx(conn)
            elif submission.enforce_concurrency_limit and self.settings.max_concurrent_runs > 0:
                self._check_global_limit_tx(conn)
            if (submission.run_kind == "production" and submission.task_max_concurrent_runs
                    and submission.trigger_source != "subflow"):
                from app.core.errors import TASK_CONCURRENCY_LIMIT_EXCEEDED
                tcnt = conn.execute(
                    text("SELECT COUNT(*) AS c FROM runs WHERE task_id=:tid AND COALESCE(run_kind,'production')='production'"
                         " AND status IN ('pending', 'running', 'waiting', 'cancelling')"
                         " AND (trigger_source IS NULL OR trigger_source != 'subflow')"),
                    {"tid": submission.task_id},
                ).fetchone()._mapping["c"]
                if int(tcnt) >= int(submission.task_max_concurrent_runs):
                    raise EngineError(
                        TASK_CONCURRENCY_LIMIT_EXCEEDED,
                        f"Task concurrency limit reached for {submission.task_id}",
                        details={"task_id": submission.task_id,
                                 "limit": submission.task_max_concurrent_runs,
                                 "active_runs": int(tcnt), "limit_source": "task"},
                    )
            self._verify_pins_tx(conn, submission.dependency_snapshot)
            if (submission.definition.settings.get("expression_clock") == "scheduled"
                    and not submission.occurrence):
                raise EngineError(TASK_VALIDATION_ERROR, "A scheduled occurrence is required")
            if not submission.run_id:
                submission.run_id=new_id("run_")
            run_id = submission.run_id
            if self._get_run_row(conn, run_id) is not None:
                run_id = new_id("run_")
            defn = submission.definition
            timeout_secs = float(defn.timeout(self.settings.default_timeout))
            self._insert_run_row(
                conn,
                run_id=run_id,
                task_id=submission.task_id,
                task_version=submission.task_version,
                definition_hash=submission.definition_hash,
                trigger_source=submission.trigger_source,
                trigger_ref=submission.trigger_ref,
                input=submission.input if isinstance(submission.input, dict) else {},
                parent_run_id=submission.parent_run_id,
                subflow_depth=submission.subflow_depth,
                dependency_snapshot=submission.dependency_snapshot,
                idempotency_scope=submission.idempotency_scope,
                idempotency_key=submission.idempotency_key,
                run_timeout_at=now + timeout_secs,
                now=now,
                run_kind=submission.run_kind,
                triggered_by=submission.triggered_by,
                rerun_of=submission.rerun_of,
            )
            if submission.occurrence:
                conn.execute(text("UPDATE runs SET scheduled_for=:fire WHERE run_id=:rid"),
                             {"rid": run_id, "fire": submission.occurrence.fire})
            if draft is not None:
                self._pin_definition_tx(conn, run_id, draft)
            if submission.audit:
                actor, request_id, action = submission.audit
                record_audit(conn, actor, request_id, action, "run", run_id)
            if submission.idempotency_scope and submission.idempotency_key:
                conn.execute(
                    text(
                        "INSERT INTO idempotency_keys (id, scope, key, request_hash, run_id, created_at)"
                        " VALUES (:id, :s, :k, :h, :rid, :now)"
                    ),
                    {
                        "id": new_id("idm_"),
                        "s": submission.idempotency_scope,
                        "k": submission.idempotency_key,
                        "h": submission.request_hash or "",
                        "rid": run_id,
                        "now": now,
                    },
                )
            state = new_execution_state(run_id)
            hooks = FlowHooks(self, conn, run_id, state)
            run_ctx = self.build_run_ctx(
                conn, run_id, submission.parent_run_id,
                submission.input if isinstance(submission.input, dict) else {}, submission.subflow_depth,
            )
            hooks.event("RUN_CREATED", None, {
                "task_id": submission.task_id,
                "task_version": submission.task_version,
                "trigger_source": submission.trigger_source,
                "trigger_ref": submission.trigger_ref,
                "dependency_snapshot": submission.dependency_snapshot,
            })
            if draft is not None:
                hooks.event("TASK_TEST_RUN_STARTED", None, {"run_kind": "test"})
            elif submission.audit and submission.audit[2] == "SCHEDULE_RUN":
                hooks.event("SCHEDULE_MANUAL_RUN", None, {"schedule_id": submission.trigger_ref})
            self.flow.start_run(defn, state, hooks, run_ctx)
            row = self.after_advance(conn, run_id, state, defn, hooks, run_ctx, now)
            return {"run": run_row_to_dict(row), "duplicate": False, "idempotency": None}

    # ==================================================================
    # child run creation (called from FlowHooks.create_child_run inside a tx)
    # ==================================================================
    def create_child_run_tx(self, conn: Any, info: dict) -> str:
        task_id = info.get("task_id")
        version = info.get("task_version")
        parent_run_id = info.get("parent_run_id")
        tv = conn.execute(
            text("SELECT * FROM task_versions WHERE task_id = :tid AND version = :ver"),
            {"tid": task_id, "ver": version},
        ).fetchone()
        if tv is None:
            raise EngineError(
                TASK_VERSION_NOT_FOUND,
                f"Subflow target task version not found: {task_id}@{version}",
                details=[{"task_id": task_id, "version": version}],
            )
        tvm = _mapping(tv)
        if tvm["status"] != "published":
            raise EngineError(
                TASK_VERSION_NOT_PUBLISHED,
                f"Subflow target task version {task_id}@{version} is not published (status={tvm['status']})",
                details=[{"task_id": task_id, "version": version, "status": tvm["status"]}],
            )
        defn = parse_definition(json_loads(tvm["definition_json"], {}) or {})
        inp = info.get("input") if isinstance(info.get("input"), dict) else {}
        schema_errors = validate_schema(defn.input_schema, inp)
        if schema_errors:
            raise EngineError(
                TASK_VALIDATION_ERROR,
                f"Subflow input does not match {task_id}@{version} input_schema",
                details=[{"field": e, "code": "INPUT_SCHEMA_VIOLATION"} for e in schema_errors],
            )
        snapshot = self.registry.build_dependency_snapshot(
            task_id, version, tvm["definition_hash"], defn.method_refs()
        )
        parent = self._get_run_row(conn, parent_run_id)
        child_kind = parent.run_kind if parent else "production"
        if child_kind == "test":
            self._check_test_capacity_tx(conn)
        elif self.settings.max_concurrent_runs > 0:
            self._check_global_limit_tx(conn)
        ordinal = conn.scalar(text("SELECT count(*) FROM runs WHERE parent_run_id=:p"), {"p": parent_run_id})
        child_run_id = frozen_value(("child", parent_run_id, ordinal), lambda: new_id("run_"))
        now = frozen_value(("child_time", child_run_id), time.time)
        depth = int(info.get("depth") or 0)
        self._insert_run_row(
            conn,
            run_id=child_run_id,
            task_id=task_id,
            task_version=version,
            definition_hash=tvm["definition_hash"],
            trigger_source="subflow", run_kind=child_kind,
            trigger_ref=parent_run_id,
            input=inp,
            parent_run_id=parent_run_id,
            subflow_depth=depth,
            dependency_snapshot=snapshot,
            idempotency_scope=None,
            idempotency_key=None,
            run_timeout_at=now + float(defn.timeout(self.settings.default_timeout)),
            now=now,
        )
        cstate = new_execution_state(child_run_id)
        chooks = FlowHooks(self, conn, child_run_id, cstate)
        crctx = self.build_run_ctx(conn, child_run_id, parent_run_id, inp, depth)
        chooks.event("RUN_CREATED", None, {
            "task_id": task_id, "task_version": version,
            "trigger_source": "subflow", "parent_run_id": parent_run_id,
            "dependency_snapshot": snapshot,
        })
        self.flow.start_run(defn, cstate, chooks, crctx)
        self.after_advance(conn, child_run_id, cstate, defn, chooks, crctx, now)
        return child_run_id

    # ==================================================================
    # ExecutionBackend: job claim / lease
    # ==================================================================
    def claim_job(self, worker_id: str, lease_seconds: float) -> Optional[ClaimedJob]:
        try:
            return self._claim_job(worker_id, lease_seconds)
        except _MissingDraft as exc:
            job = exc.args[0]
            with self.db.transaction() as conn:
                pending = conn.scalar(text(
                    "SELECT 1 FROM execution_jobs WHERE job_id=:job_id AND run_id=:run_id"
                    " AND status='pending' AND lease_version=:prior AND execution_id=:execution_id"),
                    {**job, "prior": job["lease_version"] - 1})
                row = self._get_run_row(conn, job["run_id"])
                if not pending or not row or row.status not in ("pending", "running", "waiting"):
                    return None
                run = _mapping(row)
                try:
                    self._run_definition_tx(conn, run)
                except EngineError as missing:
                    if missing.code != TASK_VERSION_NOT_FOUND:
                        raise
                    state = self._load_state_tx(conn, job["run_id"]) or new_execution_state(job["run_id"])
                    state["terminal"] = {"status": "failed", "error": missing.to_dict()}
                    self.finalize_run_tx(conn, run, state, time.time())
            return None

    def _claim_job(self, worker_id, lease_seconds):
        with self.db.transaction() as conn:
            now = time.time()
            if get_flag_tx(conn, QUEUE_PAUSED):
                return None
            j = self.db.leases.claim_tx(conn, worker_id, now, lease_seconds)
            if j is None:
                return None
            new_lease, new_attempts = j["lease_version"], j["attempts"]
            conn.execute(
                text(
                    "UPDATE node_executions SET status = 'running', attempt = :att,"
                    " started_at = COALESCE(started_at, :now) WHERE execution_id = :eid"
                ),
                {"att": new_attempts, "now": now, "eid": j["execution_id"]},
            )
            run_row = self._get_run_row(conn, j["run_id"])
            if run_row is None:
                raise RuntimeError("claimed job has no Run")
            rm = _mapping(run_row)
            if rm["status"] in ("pending", "waiting"):
                conn.execute(
                    text(
                        "UPDATE runs SET status = 'running', started_at = COALESCE(started_at, :now),"
                        " updated_at = :now, version = version + 1 WHERE run_id = :rid"
                    ),
                    {"now": now, "rid": j["run_id"]},
                )
                rm["status"] = "running"
            self._event_tx(conn, j["run_id"], "JOB_CLAIMED", j["node_id"], {
                "job_id": j["job_id"], "execution_id": j["execution_id"], "worker_id": worker_id,
                "lease_version": new_lease, "attempt": new_attempts,
            }, now)
            try:
                defn = self._run_definition_tx(conn, rm)
            except EngineError as exc:
                if rm.get("run_kind") == "test" and exc.code == TASK_VERSION_NOT_FOUND:
                    raise _MissingDraft(j) from exc
                raise
            exec_row = conn.execute(
                text("SELECT * FROM node_executions WHERE execution_id = :eid"), {"eid": j["execution_id"]}
            ).fetchone()
            if exec_row is None:
                raise RuntimeError("claimed job has no node execution")
            node_input = json_loads(exec_row._mapping["input_json"], {})
            snapshot = json_loads(rm.get("dependency_snapshot_json"), {}) or {}
            return ClaimedJob(
                worker_id=worker_id,
                job_id=j["job_id"],
                run_id=j["run_id"],
                node_id=j["node_id"],
                node_type=defn.nodes[j["node_id"]]["node_type"] if j["node_id"] in defn.nodes else "method",
                execution_id=j["execution_id"],
                attempts=new_attempts,
                max_attempts=int(j["max_attempts"] or 1),
                lease_version=new_lease,
                requeued_reason=j.get("requeued_reason"),
                input=node_input if isinstance(node_input, dict) else {},
                node_config=defn.config(j["node_id"]) if j["node_id"] in defn.nodes else {},
                run=run_row_to_dict(run_row) or {},
                definition=defn,
                dependency_snapshot=snapshot,
            )

    def renew_lease(self, job_id: str, worker_id: str, lease_version: int, lease_seconds: float) -> bool:
        with self.db.transaction() as conn:
            now = time.time()
            return self.db.leases.renew_tx(conn, job_id, worker_id, lease_version, now, lease_seconds)

    def is_execution_cancelled(self, run_id: str, execution_id: str) -> bool:
        with self.db.read() as conn:
            r = conn.execute(
                text("SELECT status, cancel_requested FROM runs WHERE run_id = :rid"), {"rid": run_id}
            ).fetchone()
            if r is not None:
                rm = r._mapping
                if int(rm["cancel_requested"] or 0) or rm["status"] in ("cancelling", "cancelled"):
                    return True
            j = conn.execute(
                text("SELECT status FROM execution_jobs WHERE execution_id = :eid"), {"eid": execution_id}
            ).fetchone()
            if j is not None and j._mapping["status"] == "cancelled":
                return True
            return False

    # ==================================================================
    # ExecutionBackend: commit success / failure
    # ==================================================================
    def _lease_lost(self, job: ClaimedJob, message: str) -> CommitOutcome:
        return CommitOutcome(
            status="lease_lost", run_id=job.run_id, job_id=job.job_id, execution_id=job.execution_id,
            error={"code": JOB_LEASE_LOST, "message": message, "details": [{"job_id": job.job_id}]},
            detail=message,
        )

    def _outcome_from_run(self, run_row: Any, job: ClaimedJob, *, node_status: Optional[str]) -> CommitOutcome:
        rd = run_row_to_dict(run_row) if run_row is not None else None
        return CommitOutcome(
            status="committed", run_id=job.run_id, job_id=job.job_id, execution_id=job.execution_id,
            node_status=node_status,
            run_status=rd["status"] if rd else None,
            response_committed=bool(rd and rd["response_committed"]),
        )

    def _duplicate_outcome(
        self, conn: Any, j: dict, *, success: bool, output: Any = None,
        skipped: bool = False, skipped_error: Optional[dict] = None,
        failure: Optional[FailureInfo] = None,
    ) -> CommitOutcome:
        ex = conn.execute(
            text("SELECT * FROM node_executions WHERE execution_id = :eid"), {"eid": j["execution_id"]}
        ).fetchone()
        if ex is None:
            raise EngineError(
                NODE_EXECUTION_CONFLICT,
                f"Execution record missing for terminal job {j['job_id']}",
                details=[{"execution_id": j["execution_id"]}],
            )
        em = _mapping(ex)
        run_row = self._get_run_row(conn, j["run_id"])
        rd = run_row_to_dict(run_row) if run_row is not None else None
        if success:
            expected_status = "skipped" if skipped else "success"
            if j["status"] != "completed" or em["status"] != expected_status:
                raise EngineError(
                    NODE_EXECUTION_CONFLICT,
                    f"Conflicting result for already committed execution {j['execution_id']}",
                    details=[{"execution_id": j["execution_id"], "job_status": j["status"],
                              "execution_status": em["status"], "submitted": "success"}],
                )
            if not skipped:
                if json_loads(em.get("output_json"), _MISSING) != output:
                    raise EngineError(
                        NODE_EXECUTION_CONFLICT,
                        f"Conflicting output for already committed execution {j['execution_id']}",
                        details=[{"execution_id": j["execution_id"]}],
                    )
        else:
            assert failure is not None
            mapped = _map_failure_status(failure.status)
            same_status = em["status"] == mapped or em["status"] == "interrupted" or (mapped == "failed" and em["status"] == "timeout")
            same_error = json_loads(em.get("error_json"), _MISSING) == failure.error
            if j["status"] != "failed" or not same_status or not same_error:
                raise EngineError(
                    NODE_EXECUTION_CONFLICT,
                    f"Conflicting failure result for already committed execution {j['execution_id']}",
                    details=[{"execution_id": j["execution_id"], "job_status": j["status"],
                              "execution_status": em["status"]}],
                )
        return CommitOutcome(
            status="committed", run_id=j["run_id"], job_id=j["job_id"], execution_id=j["execution_id"],
            node_status=em["status"], run_status=rd["status"] if rd else None,
            response_committed=bool(rd and rd["response_committed"]), detail="duplicate",
        )

    def _verify_job_for_commit(self, conn, job, worker_id, lease_version):
        state, row = self.db.leases.guard_commit_tx(conn, job, worker_id, lease_version, time.time())
        if state == "lost":
            return None, self._lease_lost(job, "job identity or lease no longer valid")
        # Terminal rows must still pass the duplicate/conflict check in the caller.
        return row, None

    def _guard_run_tx(self, conn, job):
        """All live leaf commits share the same Run gate, after duplicate replay."""
        row = self._get_run_row(conn, job.run_id)
        if row is None or row.status in FINAL_RUN_STATUSES:
            return None, self._lease_lost(job, "run is no longer active")
        rm = _mapping(row)
        if row.status == "interrupted":
            return None, CommitOutcome(status="frozen", run_id=job.run_id, job_id=job.job_id,
                                       execution_id=job.execution_id, run_status="interrupted",
                                       detail="run is interrupted")
        now = time.time()
        if row.run_timeout_at is not None and row.run_timeout_at <= now:
            self._timeout_run_tx(conn, rm, now)
            return None, self._lease_lost(job, "run deadline reached")
        if row.cancel_requested or row.status == "cancelling":
            self._complete_job_tx(conn, job.job_id, "cancelled", now)
            self._update_execution_tx(conn, job.execution_id, status="cancelled", completed_at=now,
                                      error={"code": RUN_CANCELLED, "message": "Run cancelled", "details": []})
            self._event_tx(conn, job.run_id, "JOB_CANCELLED", job.node_id,
                           {"job_id": job.job_id, "execution_id": job.execution_id, "reason": "run_cancelled"}, now)
            if not conn.execute(text(
                "SELECT 1 FROM execution_jobs WHERE run_id=:rid AND status='running' LIMIT 1"
            ), {"rid": job.run_id}).first():
                state = self._load_state_tx(conn, job.run_id) or new_execution_state(job.run_id)
                self._finalize_cancelled_tx(conn, rm, state, now)
            return None, self._outcome_from_run(self._get_run_row(conn, job.run_id), job, node_status="cancelled")
        if job.secret_refs:
            params = {"eid": job.execution_id}
            prior = conn.scalar(text("SELECT secret_refs_json FROM node_executions WHERE execution_id=:eid"), params)
            refs = set(job.secret_refs)
            refs.update((ref["name"], ref["revision"]) for ref in json_loads(prior, []))
            params["refs"] = json_dumps([{"name": n, "revision": rev} for n, rev in sorted(refs)])
            conn.execute(text("UPDATE node_executions SET secret_refs_json=:refs WHERE execution_id=:eid"), params)
        return rm, None

    def commit_leaf_wait(self, job: ClaimedJob, worker_id: str, lease_version: int,
                         wait_kind: str, wait_signal_name: Optional[str],
                         wait_deadline_at: Optional[float], event_data: Optional[dict]) -> CommitOutcome:
        with self.db.transaction() as conn:
            j, err = self._verify_job_for_commit(conn, job, worker_id, lease_version)
            if j is None:
                return err  # type: ignore[return-value]
            if j["status"] in ("completed", "failed"):
                return self._duplicate_outcome(conn, j, success=True, output=None, skipped=True, skipped_error=None)
            rm, stopped = self._guard_run_tx(conn, job)
            if stopped is not None:
                return stopped
            now = time.time()
            state = self._load_state_tx(conn, job.run_id)
            if state is None:
                return self._lease_lost(job, "execution state missing")
            state["executions"][job.execution_id]["status"] = "waiting"
            conn.execute(
                text(
                    "UPDATE node_executions SET status = 'waiting', wait_kind = :wk, wait_signal_name = :wsn,"
                    " wait_deadline_at = :wda, error_json = NULL WHERE execution_id = :eid"
                ),
                {"wk": wait_kind, "wsn": wait_signal_name, "wda": wait_deadline_at, "eid": job.execution_id},
            )
            self._complete_job_tx(conn, j["job_id"], "completed", now)
            if wait_kind == "signal":
                self._event_tx(conn, job.run_id, "NODE_WAITING_FOR_SIGNAL", job.node_id,
                               event_data or {"signal_name": wait_signal_name}, now)
            remaining = conn.execute(
                text("SELECT COUNT(*) AS c FROM execution_jobs WHERE run_id=:rid AND status IN ('pending','running')"),
                {"rid": job.run_id},
            ).fetchone()._mapping["c"]
            if int(remaining) == 0:
                conn.execute(text("UPDATE runs SET status='waiting', updated_at=:now WHERE run_id=:rid"),
                             {"now": now, "rid": job.run_id})
            self._save_checkpoint_tx(conn, job.run_id, state, now)
            refreshed = self._get_run_row(conn, job.run_id)
            return self._outcome_from_run(run_row_to_dict(refreshed), job, node_status="waiting")

    # ------------------------------------------------------------------
    # durable waits (document 14)
    # ------------------------------------------------------------------
    def _resolve_wait_success_tx(self, conn: Any, run_id: str, execution_id: str, node_id: str,
                                 output: Any, now: float) -> None:
        state = self._load_state_tx(conn, run_id)
        if state is None:
            raise EngineError(INTERNAL_ERROR, "Missing wait checkpoint")
        rm = _mapping(self._get_run_row(conn, run_id) or {})
        if not rm:
            return
        defn = self._run_definition_tx(conn, rm)
        run_ctx = self.build_run_ctx(conn, run_id, rm.get("parent_run_id"),
                                     json_loads(rm.get("input_json"), {}) or {}, int(rm.get("subflow_depth") or 0))
        hooks = FlowHooks(self, conn, run_id, state)
        conn.execute(
            text("UPDATE node_executions SET status='success', output_json=:out, error_json=NULL,"
                 " wait_kind=NULL, wait_signal_name=NULL, wait_deadline_at=NULL, completed_at=:now"
                 " WHERE execution_id=:eid"),
            {"out": json_dumps(output), "eid": execution_id, "now": now},
        )
        hooks.event("NODE_EXECUTION_SUCCEEDED", node_id, {"execution_id": execution_id, "resumed": "wait"})
        self.flow.on_leaf_success(defn, state, execution_id, node_id, output, hooks, run_ctx)
        self.after_advance(conn, run_id, state, defn, hooks, run_ctx, now)

    def _resolve_wait_failure_tx(self, conn: Any, run_id: str, execution_id: str, node_id: str,
                                 error: dict, now: float) -> None:
        state = self._load_state_tx(conn, run_id)
        if state is None:
            raise EngineError(INTERNAL_ERROR, "Missing wait checkpoint")
        rm = _mapping(self._get_run_row(conn, run_id) or {})
        if not rm:
            return
        defn = self._run_definition_tx(conn, rm)
        run_ctx = self.build_run_ctx(conn, run_id, rm.get("parent_run_id"),
                                     json_loads(rm.get("input_json"), {}) or {}, int(rm.get("subflow_depth") or 0))
        hooks = FlowHooks(self, conn, run_id, state)
        conn.execute(
            text("UPDATE node_executions SET status='timeout', error_json=:err, output_json=NULL,"
                 " wait_kind=NULL, wait_signal_name=NULL, wait_deadline_at=NULL, completed_at=:now"
                 " WHERE execution_id=:eid"),
            {"err": json_dumps(error), "eid": execution_id, "now": now},
        )
        hooks.event("SIGNAL_TIMEOUT", node_id, {"execution_id": execution_id})
        self.flow.on_leaf_failure(defn, state, execution_id, node_id, error, "timeout", hooks, run_ctx)
        self.after_advance(conn, run_id, state, defn, hooks, run_ctx, now)

    @outside_transaction
    def process_due_waits(self) -> int:
        now = time.time()
        with self.db.read() as conn:
            rows = conn.execute(
                text("SELECT * FROM node_executions WHERE status='waiting' AND wait_deadline_at <= :now"),
                {"now": now},
            ).fetchall()
        processed = 0
        for r in rows:
            try:
                with self.db.transaction() as conn:
                    # The scan is only a hint. Recheck after BEGIN IMMEDIATE,
                    # since a signal/cancellation may have won the write lock.
                    now = time.time()
                    current = conn.execute(text(
                        "SELECT n.*, r.run_timeout_at FROM node_executions n JOIN runs r ON r.run_id=n.run_id"
                        " WHERE n.execution_id=:eid AND n.status='waiting' AND n.wait_deadline_at<=:now"
                        " AND r.status IN ('running','waiting') AND r.cancel_requested=0"
                    ), {"eid": r.execution_id, "now": now}).mappings().first()
                    if current is None:
                        continue
                    rid = current["run_id"]
                    if current["run_timeout_at"] is not None and current["run_timeout_at"] <= now:
                        self._timeout_run_tx(conn, _mapping(self._get_run_row(conn, rid)), now)
                    elif current["wait_kind"] == "delay":
                        inp = json_loads(current["input_json"], {}) or {}
                        out = {"waited_seconds": inp.get("seconds", 0.0),
                               "deadline_at": ts_to_iso(current["wait_deadline_at"])}
                        self._resolve_wait_success_tx(conn, rid, r.execution_id, r.node_id, out, now)
                    elif current["wait_kind"] == "signal":
                        err = {"code": "SIGNAL_TIMEOUT", "message": "Signal wait timed out", "details": []}
                        self._resolve_wait_failure_tx(conn, rid, r.execution_id, r.node_id, err, now)
                    else:
                        continue
                processed += 1
            except Exception:
                logger.exception("wait resolution failed for %s", r.execution_id)
        return processed

    @outside_transaction
    def deliver_signal(self, run_id: str, signal_name: str, signal_id: str, payload: dict,
                       payload_hash: str, actor: str = "system", request_id: Optional[str] = None) -> dict:
        with self.db.transaction() as conn:
            now = time.time()
            run = self._get_run_row(conn, run_id)
            if run is None:
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            # idempotency (run_id, signal_id)
            existing = conn.execute(
                text("SELECT s.*, n.node_id FROM run_signals s JOIN node_executions n ON n.execution_id=s.node_execution_id WHERE s.run_id=:rid AND s.signal_id=:sid"),
                {"rid": run_id, "sid": signal_id},
            ).fetchone()
            if existing is not None:
                em = dict(existing._mapping)
                if em["payload_hash"] == payload_hash and em["signal_name"] == signal_name:
                    return {"delivered": True, "duplicate": True, "signal_id": signal_id,
                            "node_id": em["node_id"]}
                raise EngineError("SIGNAL_CONFLICT", "signal_id reused with different name or payload",
                                  details={"signal_id": signal_id, "existing_signal_name": em["signal_name"],
                                           "request_signal_name": signal_name})
            if (run.status != "waiting" or run.cancel_requested
                    or (run.run_timeout_at is not None and run.run_timeout_at <= now)):
                raise EngineError("SIGNAL_NOT_EXPECTED", "Run cannot accept new signals",
                                  details={"waiting_for": self._waiting_for_tx(conn, run_id)})
            # find target waiting node
            target = conn.execute(
                text("SELECT * FROM node_executions WHERE run_id=:rid AND status='waiting'"
                     " AND wait_kind='signal' AND wait_deadline_at>:now AND wait_signal_name=:sn ORDER BY node_id ASC LIMIT 1"),
                {"rid": run_id, "sn": signal_name, "now": now},
            ).fetchone()
            if target is None:
                raise EngineError("SIGNAL_NOT_EXPECTED", "No waiting node expects this signal name",
                                  details={"waiting_for": self._waiting_for_tx(conn, run_id)})
            tm = dict(target._mapping)
            conn.execute(
                text("INSERT INTO run_signals (signal_id, run_id, signal_name, payload_json, payload_hash,"
                     " state, node_execution_id, received_at, delivered_at) VALUES (:sid, :rid, :sn, :p, :ph,"
                     " 'delivered', :neid, :now, :now)"),
                {"sid": signal_id, "rid": run_id, "sn": signal_name, "p": json_dumps(payload),
                 "ph": payload_hash, "neid": tm["execution_id"], "now": now},
            )
            output = {"signal_name": signal_name, "payload": payload,
                      "received_at": ts_to_iso(now), "signal_id": signal_id}
            self._resolve_wait_success_tx(conn, run_id, tm["execution_id"], tm["node_id"], output, now)
            hooks = FlowHooks(self, conn, run_id, self._load_state_tx(conn, run_id) or {})
            hooks.event("SIGNAL_RECEIVED", tm["node_id"], {"signal_id": signal_id, "signal_name": signal_name})
            record_audit(conn, actor, request_id, "RUN_SIGNAL", "run", run_id,
                         detail={"signal_id": signal_id, "signal_name": signal_name})
            return {"delivered": True, "duplicate": False, "signal_id": signal_id,
                    "node_id": tm["node_id"]}

    def _waiting_for_tx(self, conn: Any, run_id: str) -> list:
        from app.runs.waits import waiting_for
        return waiting_for(conn, [run_id])[run_id]

    @outside_transaction
    def commit_leaf_success(
        self, job: ClaimedJob, worker_id: str, lease_version: int, output: Any, *,
        skipped: bool = False, skipped_error: Optional[dict] = None,
    ) -> CommitOutcome:
        with self.db.transaction() as conn:
            j, err = self._verify_job_for_commit(conn, job, worker_id, lease_version)
            if j is None:
                return err
            if j["status"] in ("completed", "failed"):
                return self._duplicate_outcome(conn, j, success=True, output=output, skipped=skipped,
                                               skipped_error=skipped_error)
            rm, stopped = self._guard_run_tx(conn, job)
            if stopped is not None:
                return stopped
            state = self._load_state_tx(conn, job.run_id)
            if state is None:
                return self._lease_lost(job, "execution state missing")
            defn = self._run_definition_tx(conn, rm)
            if job.node_id not in defn.nodes:
                return self._lease_lost(job, f"node {job.node_id} not found in task definition")
            run_ctx = self.build_run_ctx(
                conn, job.run_id, rm.get("parent_run_id"),
                json_loads(rm.get("input_json"), {}) or {}, int(rm.get("subflow_depth") or 0),
            )
            hooks = FlowHooks(self, conn, job.run_id, state)
            eid = job.execution_id
            nid = job.node_id
            node = defn.nodes[nid]
            ntype = node["node_type"]
            now = time.time()

            if ntype == "response":
                if rm.get("run_kind") == "test":
                    out = {"status_code": None, "headers": None, "body": None}
                    err = {"code": "TEST_RUN_RESPONSE_SKIPPED", "message": "Test response skipped"}
                    self._update_execution_tx(conn, eid, status="skipped", error=err, output=out,
                                              attempt=j["attempts"], completed_at=now)
                    hooks.event("NODE_EXECUTION_SKIPPED", nid, {"execution_id": eid, "reason": err["code"]})
                    self._complete_job_tx(conn, j["job_id"], "completed", now)
                    if job.input.get("body_mode") in ("stream", "sse"):
                        state["skip_live_suffix"] = True
                    self.flow.on_leaf_success(defn, state, eid, nid, out, hooks, run_ctx,
                                              skipped=True, skipped_error=err)
                    refreshed = self.after_advance(conn, job.run_id, state, defn, hooks, run_ctx, now)
                    return self._outcome_from_run(refreshed, job, node_status="skipped")
                if int(rm.get("response_committed") or 0):
                    if rm.get("response_source") == "default_timeout":
                        err = {
                            "code": HTTP_RESPONSE_ALREADY_SENT,
                            "message": "HTTP response has already been sent (default timeout response); response node skipped",
                            "details": [{"node_id": nid, "execution_id": eid}],
                        }
                        self._update_execution_tx(conn, eid, status="skipped", error=err, output=None,
                                                  attempt=j["attempts"], completed_at=now)
                        hooks.event("NODE_EXECUTION_SKIPPED", nid,
                                    {"execution_id": eid, "reason": HTTP_RESPONSE_ALREADY_SENT})
                        self._complete_job_tx(conn, j["job_id"], "completed", now)
                        if job.input.get("body_mode") in ("stream","sse"):
                            state["skip_live_suffix"]=True
                        self.flow.on_leaf_success(defn, state, eid, nid, None, hooks, run_ctx,
                                                  skipped=True, skipped_error=err)
                        refreshed = self.after_advance(conn, job.run_id, state, defn, hooks, run_ctx, now)
                        return self._outcome_from_run(refreshed, job, node_status="skipped")
                    err = {
                        "code": RESPONSE_ALREADY_COMMITTED,
                        "message": "HTTP response has already been committed by another response node",
                        "details": [{"node_id": nid, "execution_id": eid,
                                     "response_source": rm.get("response_source")}],
                    }
                    return self._fail_leaf_without_retry(
                        conn, defn, state, hooks, run_ctx, j, eid, nid, err, "failed", now, job,
                    )
                if rm["trigger_source"] not in ("api", "webhook"):
                    err = {
                        "code": RESPONSE_NODE_REQUIRES_HTTP_TRIGGER,
                        "message": f"response node '{nid}' is only allowed for api/webhook triggered runs"
                                   f" (trigger_source={rm['trigger_source']})",
                        "details": [{"node_id": nid, "trigger_source": rm["trigger_source"]}],
                    }
                    return self._fail_leaf_without_retry(
                        conn, defn, state, hooks, run_ctx, j, eid, nid, err, "failed", now, job,
                    )
                inp = job.input if isinstance(job.input, dict) else {}
                from app.http_modes import prepare
                try:
                    out = prepare(inp, self.settings, conn, job.run_id)
                    if out.get("body_mode") in ("stream","sse"):
                        self.streams.open(conn, rm, out, now)
                except EngineError as exc:
                    if exc.code == "STREAM_CAPACITY":
                        self._commit_response_tx(conn, job.run_id, source="default_error", status_code=503,
                            headers={"Retry-After":"5"}, body={"code":exc.code}, now=now)
                    return self._fail_leaf_without_retry(
                        conn, defn, state, hooks, run_ctx, j, eid, nid, exc.to_dict(), "failed", now, job)
                self._commit_response_tx(conn, job.run_id, source="response_node", status_code=out["status_code"],
                                         headers=out["headers"], body=out["body"], now=now,
                                         mode=out.get("body_mode", "json"), meta=out.get("meta"))
                self._update_execution_tx(conn, eid, status="success", output=out, clear_error=True,
                                          attempt=j["attempts"], completed_at=now)
                hooks.event("NODE_EXECUTION_SUCCEEDED", nid, {"execution_id": eid, "node_type": "response"})
                self._complete_job_tx(conn, j["job_id"], "completed", now)
                self.flow.on_leaf_success(defn, state, eid, nid, out, hooks, run_ctx)
                refreshed = self.after_advance(conn, job.run_id, state, defn, hooks, run_ctx, now)
                outcome = self._outcome_from_run(refreshed, job, node_status="success")
                outcome.response_committed = True
                return outcome

            # method node
            self._update_execution_tx(conn, eid, status="success", output=output, clear_error=True,
                                      attempt=j["attempts"], completed_at=now)
            hooks.event("NODE_EXECUTION_SUCCEEDED", nid,
                        {"execution_id": eid, "attempt": j["attempts"], "node_type": ntype})
            self._complete_job_tx(conn, j["job_id"], "completed", now)
            self.flow.on_leaf_success(defn, state, eid, nid, output, hooks, run_ctx)
            refreshed = self.after_advance(conn, job.run_id, state, defn, hooks, run_ctx, now)
            return self._outcome_from_run(refreshed, job, node_status="success")

    def _fail_leaf_without_retry(
        self, conn: Any, defn: TaskDefinition, state: dict, hooks: FlowHooks, run_ctx: dict,
        j: dict, eid: str, nid: str, err: dict, mapped: str, now: float, job: ClaimedJob,
    ) -> CommitOutcome:
        self._update_execution_tx(conn, eid, status=mapped, error=err, output=None,
                                  attempt=j["attempts"], completed_at=now)
        self._complete_job_tx(conn, j["job_id"], "failed", now)
        hooks.event("NODE_EXECUTION_FAILED", nid,
                    {"execution_id": eid, "status": mapped, "error": err, "attempt": j["attempts"]})
        self.flow.on_leaf_failure(defn, state, eid, nid, err, mapped, hooks, run_ctx)
        refreshed = self.after_advance(conn, j["run_id"], state, defn, hooks, run_ctx, now)
        outcome = self._outcome_from_run(refreshed, job, node_status=mapped)
        outcome.error = err
        return outcome

    def _retry_allowed(self, failure: FailureInfo, attempts: int, max_attempts: int) -> bool:
        if not failure.allow_retry:
            return False
        if failure.status not in (failure.retry_on or []):
            return False
        if int(attempts) >= int(max_attempts):
            return False
        if failure.side_effect:
            if failure.idempotency == "execution_id":
                return True
            if failure.idempotency == "client_key":
                return bool(failure.client_key_present)
            return False
        return True

    @outside_transaction
    def commit_leaf_failure(
        self, job: ClaimedJob, worker_id: str, lease_version: int, failure: FailureInfo,
    ) -> CommitOutcome:
        with self.db.transaction() as conn:
            j, err = self._verify_job_for_commit(conn, job, worker_id, lease_version)
            if j is None:
                return err
            if j["status"] in ("completed", "failed"):
                return self._duplicate_outcome(conn, j, success=False, failure=failure)
            rm, stopped = self._guard_run_tx(conn, job)
            if stopped is not None:
                return stopped
            state = self._load_state_tx(conn, job.run_id)
            if state is None:
                return self._lease_lost(job, "execution state missing")
            defn = self._run_definition_tx(conn, rm)
            if job.node_id not in defn.nodes:
                return self._lease_lost(job, f"node {job.node_id} not found in task definition")
            run_ctx = self.build_run_ctx(
                conn, job.run_id, rm.get("parent_run_id"),
                json_loads(rm.get("input_json"), {}) or {}, int(rm.get("subflow_depth") or 0),
            )
            hooks = FlowHooks(self, conn, job.run_id, state)
            eid = job.execution_id
            nid = job.node_id
            now = time.time()
            attempts = int(j["attempts"])
            max_attempts = int(j["max_attempts"] or 1)

            # 1) schedule retry when policy + idempotency allow it
            if rm.get("response_body_mode") not in ("stream","sse") and self._retry_allowed(failure, attempts, max_attempts):
                delay = max(0.0, float(failure.delay_seconds or 0.0))
                self._update_execution_tx(
                    conn, eid, status="pending", error=failure.error, output=None,
                    attempt=attempts, completed_at=None,
                )
                conn.execute(
                    text(
                        "UPDATE execution_jobs SET status = 'pending', available_at = :avail,"
                        " locked_by = NULL, locked_until = NULL, requeued_reason = 'retry', updated_at = :now"
                        " WHERE job_id = :jid"
                    ),
                    {"avail": now + delay, "now": now, "jid": j["job_id"]},
                )
                self._event_tx(conn, job.run_id, "NODE_RETRY_SCHEDULED", nid, {
                    "execution_id": eid, "attempt": attempts, "next_attempt": attempts + 1,
                    "delay_seconds": delay, "error": failure.error,
                }, now)
                return CommitOutcome(
                    status="retry_scheduled", run_id=job.run_id, job_id=job.job_id, execution_id=eid,
                    node_status="pending", run_status=rm["status"], retry_delay=delay, error=failure.error,
                )

            # 2) uncertain external side effect -> interrupted (never pretend success)
            if failure.status in ("execution_error", "timeout") and failure.side_effect and (
                failure.idempotency == "none"
                or (failure.idempotency == "client_key" and not failure.client_key_present)
            ):
                reason = {
                    "code": SIDE_EFFECT_UNCONFIRMED,
                    "message": "External side effect could not be confirmed after a failed execution; node marked interrupted",
                    "details": [{
                        "node_id": nid, "execution_id": eid, "attempt": attempts,
                        "idempotency": failure.idempotency, "cause": failure.error,
                    }],
                }
                return self._interrupt_execution_tx(conn, j, rm, state, eid, nid, reason, now)

            # 3) final node failure
            mapped = _map_failure_status(failure.status)
            return self._fail_leaf_without_retry(
                conn, defn, state, hooks, run_ctx, j, eid, nid, failure.error, mapped, now, job,
            )

    # ==================================================================
    # interruption (unconfirmed side effect / frozen provider)
    # ==================================================================
    def _interrupt_execution_tx(
        self, conn: Any, j: dict, rm: dict, state: dict, eid: str, nid: str, error_obj: dict, now: float,
    ) -> CommitOutcome:
        run_id = j["run_id"]
        self.streams.finish(conn,run_id,"INTERRUPTED",now,"STREAM_INTERRUPTED")
        self._update_execution_tx(conn, eid, status="interrupted", error=error_obj, output=None,
                                  attempt=j["attempts"], completed_at=now)
        self._complete_job_tx(conn, j["job_id"], "failed", now, requeued_reason="interrupted")
        conn.execute(
            text(
                "UPDATE runs SET status = 'interrupted', error_json = :err, updated_at = :now,"
                " version = version + 1 WHERE run_id = :rid"
            ),
            {"err": json_dumps(error_obj), "now": now, "rid": run_id},
        )
        self._save_checkpoint_tx(conn, run_id, state, now)
        self._event_tx(conn, run_id, "NODE_EXECUTION_INTERRUPTED", nid,
                       {"execution_id": eid, "error": error_obj}, now)
        self._event_tx(conn, run_id, "RUN_INTERRUPTED", None, {"error": error_obj}, now)
        return CommitOutcome(
            status="committed", run_id=run_id, job_id=j["job_id"], execution_id=eid,
            node_status="interrupted", run_status="interrupted", error=error_obj,
        )

    def interrupt_execution(
        self, job: ClaimedJob, worker_id: str, lease_version: int, error_obj: dict,
    ) -> CommitOutcome:
        with self.db.transaction() as conn:
            j, err = self._verify_job_for_commit(conn, job, worker_id, lease_version)
            if j is None:
                return err
            if j["status"] in ("completed", "failed"):
                ex = conn.execute(
                    text("SELECT * FROM node_executions WHERE execution_id = :eid"), {"eid": j["execution_id"]}
                ).fetchone()
                if (j["status"] == "failed" and ex is not None
                        and ex._mapping["status"] == "interrupted"
                        and json_loads(ex._mapping.get("error_json"), _MISSING) == error_obj):
                    run_row = self._get_run_row(conn, j["run_id"])
                    rd = run_row_to_dict(run_row) if run_row is not None else None
                    return CommitOutcome(
                        status="committed", run_id=j["run_id"], job_id=j["job_id"],
                        execution_id=j["execution_id"], node_status="interrupted",
                        run_status=rd["status"] if rd else None, error=error_obj, detail="duplicate",
                    )
                raise EngineError(
                    NODE_EXECUTION_CONFLICT,
                    f"Conflicting result for already committed execution {j['execution_id']}",
                    details=[{"execution_id": j["execution_id"]}],
                )
            rm, stopped = self._guard_run_tx(conn, job)
            if stopped is not None:
                return stopped
            state = self._load_state_tx(conn, job.run_id)
            if state is None:
                return self._lease_lost(job, "execution state missing")
            return self._interrupt_execution_tx(conn, j, rm, state, job.execution_id, job.node_id, error_obj, time.time())

    # ==================================================================
    # ExecutionBackend: checkpoint / recovery / cancel / query / resume
    # ==================================================================
    def save_checkpoint(self, run_id: str, state: dict) -> int:
        now = time.time()
        with self.db.transaction() as conn:
            if self._get_run_row(conn, run_id) is None:
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            return self._save_checkpoint_tx(conn, run_id, state, now)

    def _method_row_for_job_tx(self, conn: Any, defn: TaskDefinition, node_id: str) -> Optional[dict]:
        if node_id not in defn.nodes:
            return None
        cfg = defn.config(node_id)
        mid = cfg.get("method_id")
        ver = cfg.get("method_version")
        if not mid or not ver:
            return None
        row = conn.execute(
            text("SELECT * FROM method_registry WHERE method_id = :mid AND version = :ver"),
            {"mid": mid, "ver": ver},
        ).fetchone()
        return _mapping(row) if row is not None else None

    def _provider_error(self, run_id: str, *, resuming=False):
        # Snapshots are immutable. Never import a plugin or call its hooks while
        # holding a write transaction. Run state is rechecked by each caller.
        with self.db.read() as conn:
            row = self._get_run_row(conn, run_id)
            if row is None:
                return None
            rm = _mapping(row)
        if (rm["status"] in FINAL_RUN_STATUSES or rm["status"] == "cancelling"
                or (rm["status"] == "interrupted") != resuming or rm.get("cancel_requested")):
            return None
        snapshot = json_loads(rm.get("dependency_snapshot_json"), {}) or {}
        try:
            for dep in snapshot.get("methods", []):
                self.registry.resolve_for_frozen_run(dep)
            for pin in snapshot.get("functions", []):
                if pin.get("provider_type") == "plugin":
                    self.registry.ensure_frozen_function(pin)
        except EngineError as exc:
            return exc
        return None

    @outside_transaction
    def recover_run(self, run_id: str) -> dict:
        provider_error = self._provider_error(run_id)
        with self.db.transaction() as conn:
            row = self._get_run_row(conn, run_id)
            if row is None:
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            rm = _mapping(row)
            if rm["status"] in FINAL_RUN_STATUSES or rm["status"] == "interrupted":
                return run_row_to_dict(row)  # type: ignore[return-value]
            now = time.time()

            if rm.get("run_timeout_at") is not None and float(rm["run_timeout_at"]) <= now:
                return self._timeout_run_tx(conn, rm, now)

            cancel_req = bool(int(rm.get("cancel_requested") or 0)) or rm["status"] == "cancelling"
            if not cancel_req and provider_error is not None:
                err_obj = {
                    "code": FROZEN_PROVIDER_UNAVAILABLE,
                    "message": provider_error.message or "Frozen provider unavailable during recovery",
                    "details": provider_error.details or [{"run_id": run_id}],
                }
                state = self._load_state_tx(conn, run_id)
                conn.execute(
                    text(
                        "UPDATE runs SET status = 'interrupted', error_json = :err, updated_at = :now,"
                        " version = version + 1 WHERE run_id = :rid"
                    ),
                    {"err": json_dumps(err_obj), "now": now, "rid": run_id},
                )
                if state is not None:
                    self._save_checkpoint_tx(conn, run_id, state, now)
                self._event_tx(conn, run_id, "RUN_INTERRUPTED", None,
                               {"error": err_obj, "phase": "recovery"}, now)
                return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]

            state = self._load_state_tx(conn, run_id)
            if state is None:
                err_obj = {
                    "code": RECOVERY_FAILED,
                    "message": "Execution checkpoint is missing or corrupted; run cannot be resumed automatically",
                    "details": [{"run_id": run_id}],
                }
                conn.execute(
                    text(
                        "UPDATE runs SET status = 'interrupted', error_json = :err, updated_at = :now,"
                        " version = version + 1 WHERE run_id = :rid"
                    ),
                    {"err": json_dumps(err_obj), "now": now, "rid": run_id},
                )
                self._event_tx(conn, run_id, "RUN_INTERRUPTED", None,
                               {"error": err_obj, "phase": "recovery"}, now)
                return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]
            try:
                defn = self._run_definition_tx(conn, rm)
            except EngineError as exc:
                err_obj = {
                    "code": RECOVERY_FAILED,
                    "message": f"Task definition unavailable during recovery: {exc.message}",
                    "details": [{"run_id": run_id}],
                }
                conn.execute(
                    text(
                        "UPDATE runs SET status = 'interrupted', error_json = :err, updated_at = :now,"
                        " version = version + 1 WHERE run_id = :rid"
                    ),
                    {"err": json_dumps(err_obj), "now": now, "rid": run_id},
                )
                self._save_checkpoint_tx(conn, run_id, state, now)
                self._event_tx(conn, run_id, "RUN_INTERRUPTED", None,
                               {"error": err_obj, "phase": "recovery"}, now)
                return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]
            hooks = FlowHooks(self, conn, run_id, state)
            run_ctx = self.build_run_ctx(
                conn, run_id, rm.get("parent_run_id"),
                json_loads(rm.get("input_json"), {}) or {}, int(rm.get("subflow_depth") or 0),
            )
            orphan = conn.execute(text(
                "SELECT n.execution_id,n.node_id,n.status FROM node_executions n WHERE n.run_id=:rid"
                " AND n.node_type IN ('method','response') AND n.status IN ('pending','running')"
                " AND NOT EXISTS(SELECT 1 FROM execution_jobs j WHERE j.execution_id=n.execution_id) LIMIT 1"),
                {"rid": run_id}).first()
            if orphan and not cancel_req:
                # Missing history cannot prove a previous external attempt was harmless.
                error = {"code": SIDE_EFFECT_UNCONFIRMED if orphan.status == "running" else RECOVERY_FAILED,
                         "message": "Execution job is missing", "details": [{"execution_id": orphan.execution_id}]}
                conn.execute(text("UPDATE runs SET status='interrupted',error_json=:error,updated_at=:now,"
                                  " version=version+1 WHERE run_id=:rid"),
                             {"error": json_dumps(error), "now": now, "rid": run_id})
                self._update_execution_tx(conn, orphan.execution_id, status="interrupted", error=error, completed_at=now)
                state["executions"][orphan.execution_id]["status"] = "interrupted"
                self._save_checkpoint_tx(conn, run_id, state, now)
                self._event_tx(conn, run_id, "RUN_INTERRUPTED", None, {"error": error}, now)
                return run_row_to_dict(self._get_run_row(conn, run_id))
            changed = False

            jobs = conn.execute(
                text("SELECT * FROM execution_jobs WHERE run_id = :rid AND status IN ('pending', 'running')"),
                {"rid": run_id},
            ).fetchall()
            for jr in jobs:
                j = _mapping(jr)
                if j["status"] != "running":
                    continue
                j = self.db.leases.guard_expired_tx(conn, j["job_id"], j["lease_version"], now)
                if j is None:
                    continue
                if rm.get("response_body_mode") in ("sse","stream"):
                    self._interrupt_execution_tx(conn,j,rm,state,j["execution_id"],j["node_id"],
                        {"code":"STREAM_INTERRUPTED","message":"Stream lease lost"},now)
                    return run_row_to_dict(self._get_run_row(conn,run_id))
                new_lv = int(j["lease_version"]) + 1
                if cancel_req:
                    conn.execute(
                        text(
                            "UPDATE execution_jobs SET status = 'cancelled', locked_by = NULL, locked_until = NULL,"
                            " lease_version = :lv, requeued_reason = 'lease_expired', updated_at = :now"
                            " WHERE job_id = :jid"
                        ),
                        {"lv": new_lv, "now": now, "jid": j["job_id"]},
                    )
                    conn.execute(
                        text(
                            "UPDATE node_executions SET status = 'cancelled', error_json = :err,"
                            " completed_at = COALESCE(completed_at, :now) WHERE execution_id = :eid"
                            " AND status IN ('pending', 'running')"
                        ),
                        {
                            "err": json_dumps({"code": RUN_CANCELLED, "message": "Run was cancelled",
                                               "details": [{"run_id": run_id}]}),
                            "now": now, "eid": j["execution_id"],
                        },
                    )
                    self._event_tx(conn, run_id, "JOB_CANCELLED", j["node_id"],
                                   {"job_id": j["job_id"], "execution_id": j["execution_id"],
                                    "reason": "lease_expired"}, now)
                    changed = True
                    continue
                meta = self._method_row_for_job_tx(conn, defn, j["node_id"])
                side = bool(int(meta.get("side_effect") or 0)) if meta else False
                idem = (meta.get("idempotency") or "none") if meta else "none"
                if side and (idem == "none" or (idem == "client_key" and not rm.get("idempotency_key"))):
                    err_obj = {
                        "code": SIDE_EFFECT_UNCONFIRMED,
                        "message": "Worker lease expired while a non-idempotent side-effecting node was running;"
                                   " node marked interrupted",
                        "details": [{"node_id": j["node_id"], "execution_id": j["execution_id"],
                                     "idempotency": idem}],
                    }
                    conn.execute(
                        text(
                            "UPDATE execution_jobs SET status = 'failed', locked_by = NULL, locked_until = NULL,"
                            " lease_version = :lv, requeued_reason = 'interrupted', updated_at = :now"
                            " WHERE job_id = :jid"
                        ),
                        {"lv": new_lv, "now": now, "jid": j["job_id"]},
                    )
                    self._update_execution_tx(conn, j["execution_id"], status="interrupted", error=err_obj,
                                              output=None, completed_at=now)
                    conn.execute(
                        text(
                            "UPDATE runs SET status = 'interrupted', error_json = :err, updated_at = :now,"
                            " version = version + 1 WHERE run_id = :rid"
                        ),
                        {"err": json_dumps(err_obj), "now": now, "rid": run_id},
                    )
                    self._save_checkpoint_tx(conn, run_id, state, now)
                    self._event_tx(conn, run_id, "NODE_EXECUTION_INTERRUPTED", j["node_id"],
                                   {"execution_id": j["execution_id"], "error": err_obj}, now)
                    self._event_tx(conn, run_id, "RUN_INTERRUPTED", None,
                                   {"error": err_obj, "phase": "recovery"}, now)
                    return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]
                # requeue for another worker; fencing token already incremented
                conn.execute(
                    text(
                        "UPDATE execution_jobs SET status = 'pending', locked_by = NULL, locked_until = NULL,"
                        " lease_version = :lv, requeued_reason = 'lease_expired', available_at = :now,"
                        " updated_at = :now WHERE job_id = :jid"
                    ),
                    {"lv": new_lv, "now": now, "jid": j["job_id"]},
                )
                conn.execute(
                    text("UPDATE node_executions SET status = 'pending' WHERE execution_id = :eid AND status = 'running'"),
                    {"eid": j["execution_id"]},
                )
                self._event_tx(conn, run_id, "JOB_LEASE_EXPIRED", j["node_id"], {
                    "job_id": j["job_id"], "execution_id": j["execution_id"],
                    "old_lease_version": j["lease_version"], "new_lease_version": new_lv,
                }, now)
                self._event_tx(conn, run_id, "JOB_REQUEUED", j["node_id"], {
                    "job_id": j["job_id"], "execution_id": j["execution_id"], "reason": "lease_expired",
                }, now)
                changed = True

            has_ready_subflow = False
            if state.get("terminal") is None:
                for scope in (state.get("scopes") or {}).values():
                    if isinstance(scope, dict) and scope.get("type") == "subflow" and scope.get("status") == "waiting":
                        cid = scope.get("child_run_id")
                        if not cid:
                            continue
                        crow = self._get_run_row(conn, cid)
                        if crow is not None and crow._mapping["status"] in FINAL_RUN_STATUSES:
                            has_ready_subflow = True
                            break

            if changed or has_ready_subflow or state.get("terminal") is not None or cancel_req:
                self._event_tx(conn, run_id, "RUN_RECOVERED", None,
                               {"changed_jobs": changed, "ready_subflows": has_ready_subflow}, now)
                refreshed = self.after_advance(conn, run_id, state, defn, hooks, run_ctx, now)
                return run_row_to_dict(refreshed)  # type: ignore[return-value]
            return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]

    def _recovery_marker(self, run_id: str):
        with self.db.read() as conn:
            return conn.execute(text(
                "SELECT coalesce((SELECT version FROM runs WHERE run_id=:rid),0),"
                " (SELECT count(*) FROM execution_events WHERE run_id=:rid)"),
                {"rid": run_id}).one()

    def recover_due(self):
        """Inspect a bounded rotating page in addition to all expired leases."""
        self.process_due_waits()
        with self.db.read() as conn:
            due = set(conn.scalars(text(
                "SELECT DISTINCT j.run_id FROM execution_jobs j JOIN runs r ON r.run_id=j.run_id"
                " WHERE j.status='running' AND (j.locked_until IS NULL OR j.locked_until<=:now)"
                " AND r.status IN ('running','pending','waiting','cancelling')"), {"now": time.time()}))
            page = conn.execute(text(
                "SELECT r.run_id,r.status,r.version,"
                " EXISTS(SELECT 1 FROM execution_checkpoints c WHERE c.run_id=r.run_id) AS checkpoint,"
                " EXISTS(SELECT 1 FROM node_executions n WHERE n.run_id=r.run_id"
                " AND n.node_type IN ('method','response') AND n.status IN ('pending','running')"
                " AND NOT EXISTS(SELECT 1 FROM execution_jobs j WHERE j.execution_id=n.execution_id)) AS orphan"
                " FROM runs r WHERE r.run_id>:cursor AND r.status IN ('pending','running','waiting','cancelling')"
                " ORDER BY r.run_id LIMIT 100"), {"cursor": self._recovery_cursor}).all()
        self._recovery_cursor = page[-1].run_id if len(page) == 100 else ""
        for row in page:
            if row.orphan or not row.checkpoint or row.status == "cancelling":
                due.add(row.run_id)
        repaired, skipped = [], 0
        for rid in due:
            try:
                before = self._recovery_marker(rid)
                result = self.recover_run(rid)
                after = self._recovery_marker(rid)
                if result.get("version") != before[0] or after[1] != before[1]:
                    repaired.append(rid)
                else:
                    skipped += 1
            except Exception:
                logger.exception("Recovery failed for %s", rid)
        self.recovery_counts = dict(
            scanned=len(page), suspected=len(due), repaired=len(repaired), skipped=skipped
        )
        return repaired

    def recover_all(self) -> list[str]:
        """Scan every non-final Run and apply recovery (startup + periodic)."""
        recovered: list[str] = []
        self.process_due_waits()
        with self.db.read() as conn:
            rows = conn.execute(
                text("SELECT run_id FROM runs WHERE status IN ('pending', 'running', 'waiting', 'cancelling')")
            ).fetchall()
        for r in rows:
            rid = r._mapping["run_id"]
            try:
                self.recover_run(rid)
                recovered.append(rid)
            except EngineError as exc:
                logger.error("recovery error for run %s: %s", rid, exc.message)
            except Exception:  # noqa: BLE001
                logger.exception("unexpected recovery error for run %s", rid)
        return recovered

    def timeout_due_runs(self) -> list[str]:
        now = time.time()
        timed_out: list[str] = []
        with self.db.read() as conn:
            rows = conn.execute(
                text(
                    "SELECT run_id FROM runs WHERE status IN ('pending', 'running', 'waiting', 'cancelling')"
                    " AND run_timeout_at IS NOT NULL AND run_timeout_at <= :now"
                ),
                {"now": now},
            ).fetchall()
        for r in rows:
            rid = r._mapping["run_id"]
            try:
                with self.db.transaction() as conn:
                    row = self._get_run_row(conn, rid)
                    if row is None:
                        continue
                    rm = _mapping(row)
                    if rm["status"] in FINAL_RUN_STATUSES or rm["status"] == "interrupted":
                        continue
                    self._timeout_run_tx(conn, rm, now)
                timed_out.append(rid)
            except Exception:  # noqa: BLE001
                logger.exception("failed to time out run %s", rid)
        return timed_out

    def cancel_run(self, run_id: str, *, audit=None) -> dict:
        with self.db.transaction() as conn:
            row = self._get_run_row(conn, run_id)
            if row is None:
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            rm = _mapping(row)
            if rm["status"] in FINAL_RUN_STATUSES:
                raise EngineError(
                    RUN_ALREADY_TERMINAL,
                    f"Run {run_id} is already in terminal state '{rm['status']}'",
                    details=[{"run_id": run_id, "status": rm["status"]}],
                )
            if rm["status"] != "cancelling":
                self._cancel_run_tx(conn, rm, time.time())
                if audit:
                    record_audit(conn, *audit, "RUN_CANCEL", "run", run_id)
            return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]

    @outside_transaction
    def resume_run(self, run_id: str, *, allow_side_effect_retry: bool = False, audit=None) -> dict:
        provider_error = self._provider_error(run_id, resuming=True)
        with self.db.transaction() as conn:
            row = self._get_run_row(conn, run_id)
            if row is None:
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            rm = _mapping(row)
            if rm.get("response_body_mode") in ("stream","sse"):
                raise EngineError(RUN_NOT_RESUMABLE,"A committed live producer cannot restart")
            if rm["status"] != "interrupted":
                raise EngineError(
                    RUN_NOT_RESUMABLE,
                    f"Run {run_id} is not interrupted (status={rm['status']})",
                    details=[{"run_id": run_id, "status": rm["status"]}],
                )
            err = json_loads(rm.get("error_json"), {}) or {}
            if err.get("code") == SIDE_EFFECT_UNCONFIRMED and not allow_side_effect_retry:
                raise EngineError(
                    RUN_NOT_RESUMABLE,
                    "Run is interrupted by an unconfirmed external side effect; explicit confirmation is required",
                    details=[{"run_id": run_id, "reason": SIDE_EFFECT_UNCONFIRMED}],
                )
            if provider_error is not None:
                raise EngineError(
                    FROZEN_PROVIDER_UNAVAILABLE,
                    f"Frozen provider still unavailable: {provider_error.message}",
                    details=[{"run_id": run_id}],
                )
            state = self._load_state_tx(conn, run_id)
            if state is None:
                raise EngineError(RUN_NOT_RESUMABLE, "Execution state is missing; run cannot be resumed",
                                  details=[{"run_id": run_id}])
            defn = self._run_definition_tx(conn, rm)
            now = time.time()
            execs = conn.execute(
                text(
                    "SELECT * FROM node_executions WHERE run_id = :rid"
                    " AND status IN ('pending', 'running', 'interrupted') ORDER BY created_at"
                ),
                {"rid": run_id},
            ).fetchall()
            count = 0
            for er in execs:
                e = _mapping(er)
                eid = e["execution_id"]
                node = defn.nodes.get(e["node_id"])
                if node is None or node["node_type"] not in ("method", "response"):
                    continue
                job_row = conn.execute(
                    text("SELECT * FROM execution_jobs WHERE execution_id = :eid"), {"eid": eid}
                ).fetchone()
                if job_row is not None:
                    jm = _mapping(job_row)
                    if jm["status"] == "pending" and e["status"] == "pending":
                        count += 1
                        continue
                    new_lv = int(jm["lease_version"]) + (1 if jm["status"] == "running" else 0)
                    conn.execute(
                        text(
                            "UPDATE execution_jobs SET status = 'pending', available_at = :now, locked_by = NULL,"
                            " locked_until = NULL, requeued_reason = 'resume', updated_at = :now,"
                            " lease_version = :lv WHERE job_id = :jid"
                        ),
                        {"now": now, "lv": new_lv, "jid": jm["job_id"]},
                    )
                    self._update_execution_tx(conn, eid, status="pending", output=None, error=None,
                                              completed_at=None)
                    count += 1
                else:
                    maxa = 1
                    if node["node_type"] == "method" and isinstance(node.get("config", {}).get("retry"), dict):
                        maxa = max(1, int(node["config"]["retry"].get("max_attempts") or 1))
                    conn.execute(
                        text(
                            "INSERT INTO execution_jobs (job_id, run_id, node_id, execution_id, status, attempts,"
                            " max_attempts, available_at, lease_version, created_at, updated_at)"
                            " VALUES (:jid, :rid, :nid, :eid, 'pending', 0, :maxa, :now, 0, :now, :now)"
                        ),
                        {"jid": new_id("job_"), "rid": run_id, "nid": e["node_id"], "eid": eid,
                         "maxa": maxa, "now": now},
                    )
                    self._update_execution_tx(conn, eid, status="pending", output=None, error=None,
                                              completed_at=None)
                    count += 1
            if count == 0:
                raise EngineError(RUN_NOT_RESUMABLE, "No interrupted or pending node execution can be resumed",
                                  details=[{"run_id": run_id}])
            state["cancel_requested"] = False
            conn.execute(
                text(
                    "UPDATE runs SET status = 'running', cancel_requested = 0, error_json = NULL,"
                    " finished_at = NULL, updated_at = :now, started_at = COALESCE(started_at, :now),"
                    " version = version + 1 WHERE run_id = :rid"
                ),
                {"now": now, "rid": run_id},
            )
            self._save_checkpoint_tx(conn, run_id, state, now)
            if audit:
                record_audit(conn, *audit, "RUN_RESUME", "run", run_id)
            self._event_tx(conn, run_id, "RUN_RESUMED", None,
                           {"run_id": run_id, "resumed_executions": count}, now)
            return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]

    # ==================================================================
    # default timeout response & queries
    # ==================================================================
    def commit_default_timeout_response(self, run_id: str) -> dict:
        with self.db.transaction() as conn:
            row = self._get_run_row(conn, run_id)
            if row is None:
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            rm = _mapping(row)
            if not int(rm.get("response_committed") or 0):
                self._commit_response_tx(
                    conn, run_id, source="default_timeout",
                    status_code=self.settings.default_timeout_status, headers=JSON_HEADERS,
                    body=self.settings.default_timeout_body, now=time.time(),
                )
            return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]

    def _route_default(self, conn, run_id, source, entry, now):
        from app.http_modes import prepare
        try:
            out = prepare(entry, self.settings)
        except EngineError:
            return False
        return self._commit_response_tx(conn, run_id, source=source, status_code=out["status_code"],
                                        headers=out["headers"], body=out["body"], now=now,
                                        mode=out.get("body_mode", "json"), meta=out.get("meta"))

    def commit_custom_default_response(self, run_id: str, source: str, entry: dict) -> dict:
        """Commit a route-specific default response (document 12 section 3.6)."""
        with self.db.transaction() as conn:
            row = self._get_run_row(conn, run_id)
            if row is None:
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            rm = _mapping(row)
            if not int(rm.get("response_committed") or 0):
                self._route_default(conn, run_id, source, entry, time.time())
            return run_row_to_dict(self._get_run_row(conn, run_id))  # type: ignore[return-value]

    def get_response(self, run_id: str) -> Optional[dict]:
        with self.db.read() as conn:
            row = conn.execute(text(
                "SELECT response_committed, response_source, response_status_code, response_headers_json,"
                " response_body_json, response_body_mode, response_meta_json, response_committed_at"
                " FROM runs WHERE run_id=:rid"), {"rid": run_id}).first()
        if row is None:
            raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
        if not row.response_committed:
            return None
        return {
            "run_id": run_id, "committed": True, "source": row.response_source,
            "status_code": row.response_status_code, "headers": json_loads(row.response_headers_json, {}),
            "body": json_loads(row.response_body_json, None), "body_mode": row.response_body_mode or "json",
            "meta": json_loads(row.response_meta_json, None), "committed_at": row.response_committed_at,
        }

    def get_run_status(self, run_id: str) -> dict:
        with self.db.read() as conn:
            row = self._get_run_row(conn, run_id)
        if row is None:
            raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
        return run_row_to_dict(row)  # type: ignore[return-value]

    def get_execution_state(self, run_id: str) -> dict:
        with self.db.read() as conn:
            row = self._get_run_row(conn, run_id)
            if row is None:
                raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
            state = self._load_state_tx(conn, run_id)
        if state is None:
            raise EngineError(RUN_NOT_FOUND, f"Execution state not found for run {run_id}",
                              details=[{"run_id": run_id}])
        return state
