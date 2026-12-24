"""FlowHooks adapter for the built-in Execution Backend.

Every hook runs on the *same database connection / transaction* as the flow
advance that triggered it, so node results, checkpoints, follow-up jobs, child
runs and events are committed atomically (spec section 10.6).
"""
from __future__ import annotations

import time
from typing import Any, Optional

from sqlalchemy import text

from app.core.errors import RUN_CANCELLED
from app.core.utils import json_dumps, new_id

_UNSET = object()


class FlowHooks:
    def __init__(self, backend: Any, conn: Any, run_id: str, state: dict) -> None:
        self.backend = backend
        self.conn = conn
        self.run_id = run_id
        self.state = state

    # ------------------------------------------------------------------
    def now(self) -> float:
        return time.time()

    def event(self, event_type: str, node_id: Optional[str], data: Any = None) -> None:
        self.conn.execute(
            text(
                "INSERT INTO execution_events (run_id, event_type, node_id, event_data_json, created_at)"
                " VALUES (:rid, :etype, :nid, :data, :now)"
            ),
            {
                "rid": self.run_id,
                "etype": event_type,
                "nid": node_id,
                "data": json_dumps(data) if data is not None else None,
                "now": time.time(),
            },
        )

    # ------------------------------------------------------------------
    def record_execution(
        self,
        *,
        node_id: str,
        node_type: str,
        scope_key: str,
        status: str,
        input: Any = None,
        output: Any = None,
        error: Any = None,
        token_id: Optional[str] = None,
        started_at: Optional[float] = None,
        completed_at: Optional[float] = None,
    ) -> str:
        eid = new_id("exe_")
        now = time.time()
        self.conn.execute(
            text(
                "INSERT INTO node_executions (execution_id, run_id, node_id, node_type, scope_key, status,"
                " attempt, token_id, input_json, output_json, error_json, created_at, started_at, completed_at)"
                " VALUES (:eid, :rid, :nid, :ntype, :skey, :status, 0, :tid, :inp, :out, :err, :now, :started, :completed)"
            ),
            {
                "eid": eid,
                "rid": self.run_id,
                "nid": node_id,
                "ntype": node_type,
                "skey": scope_key or "",
                "status": status,
                "tid": token_id,
                "inp": json_dumps(input) if input is not None else None,
                "out": json_dumps(output) if output is not None else None,
                "err": json_dumps(error) if error is not None else None,
                "now": now,
                "started": started_at,
                "completed": completed_at,
            },
        )
        return eid

    def update_execution(
        self,
        execution_id: str,
        *,
        status: Optional[str] = None,
        output: Any = _UNSET,
        error: Any = _UNSET,
        completed_at: Optional[float] = None,
    ) -> None:
        sets: list[str] = []
        params: dict[str, Any] = {"eid": execution_id}
        if status is not None:
            if execution_id in self.state["executions"]:
                self.state["executions"][execution_id]["status"] = status
            sets.append("status = :status")
            params["status"] = status
        if output is not _UNSET:
            sets.append("output_json = :out")
            params["out"] = json_dumps(output)
        if error is not _UNSET:
            sets.append("error_json = :err")
            params["err"] = json_dumps(error)
        if completed_at is not None:
            sets.append("completed_at = :completed")
            params["completed"] = completed_at
        if not sets:
            return
        self.conn.execute(
            text(f"UPDATE node_executions SET {', '.join(sets)} WHERE execution_id = :eid"),
            params,
        )

    # ------------------------------------------------------------------
    def enqueue_job(self, *, execution_id: str, node_id: str, max_attempts: int = 1, node_type: str = "method") -> str:
        now = time.time()
        job_id = new_id("job_")
        self.conn.execute(
            text(
                "INSERT INTO execution_jobs (job_id, run_id, node_id, execution_id, status, attempts, max_attempts,"
                " available_at, lease_version, created_at, updated_at)"
                " VALUES (:jid, :rid, :nid, :eid, 'pending', 0, :maxa, :now, 0, :now, :now)"
            ),
            {
                "jid": job_id,
                "rid": self.run_id,
                "nid": node_id,
                "eid": execution_id,
                "maxa": max(1, int(max_attempts or 1)),
                "now": now,
            },
        )
        self.event("JOB_ENQUEUED", node_id, {"execution_id": execution_id, "job_id": job_id, "node_type": node_type})
        return job_id

    # ------------------------------------------------------------------
    def create_child_run(self, info: dict) -> str:
        return self.backend.create_child_run_tx(self.conn, info)

    def cancel_pending_execution(self, execution_id: str) -> bool:
        row = self.conn.execute(
            text("SELECT * FROM execution_jobs WHERE execution_id = :eid"), {"eid": execution_id}
        ).fetchone()
        if row is None:
            return False
        j = row._mapping
        now = time.time()
        err = {
            "code": RUN_CANCELLED,
            "message": "job cancelled because another parallel branch failed (fail_fast)",
            "details": [],
        }
        if j["status"] == "completed":
            return bool(self.conn.execute(text(
                "UPDATE node_executions SET status='cancelled', completed_at=:now, error_json=:err,"
                " wait_kind=NULL, wait_signal_name=NULL, wait_deadline_at=NULL"
                " WHERE execution_id=:eid AND status='waiting'"
            ), {"now": now, "err": json_dumps(err), "eid": execution_id}).rowcount)
        if j["status"] != "pending":
            return False
        self.conn.execute(
            text(
                "UPDATE execution_jobs SET status='cancelled', locked_by=NULL, locked_until=NULL, updated_at=:now"
                " WHERE job_id=:jid AND status='pending'"
            ),
            {"now": now, "jid": j["job_id"]},
        )
        self.conn.execute(
            text(
                "UPDATE node_executions SET status='cancelled', error_json=:err, completed_at=:now"
                " WHERE execution_id=:eid AND status='pending'"
            ),
            {"err": json_dumps(err), "now": now, "eid": execution_id},
        )
        self.event("JOB_CANCELLED", j["node_id"], {"job_id": j["job_id"], "execution_id": execution_id, "reason": "fail_fast"})
        return True
