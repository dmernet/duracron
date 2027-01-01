"""Read persisted observations only. Never start, resume or mutate a run."""
from sqlalchemy import text

from app.core.errors import EngineError
from app.core.utils import ts_to_iso
from app.runs.service import format_node_execution


def _local_samples(engine, run_id, scope, outputs, warnings):
    """Use only immutable iteration inputs, never the latest mutable loop state."""
    path = scope.split("/")
    iteration = next((s for s in reversed(path) if s.startswith("iter:")), None)
    if not iteration:
        return {}
    try:
        state = engine.run_service.get_execution_state(run_id)
    except EngineError as exc:
        if exc.code != "RUN_NOT_FOUND":
            raise
        state = {}
    scopes = state.get("scopes", {})
    sample = scopes.get(iteration)
    if not sample:
        warnings.append("Iteration input was not retained.")
        return {}
    parent = scopes.get(sample["loop_scope_id"], {})
    local = "/".join(path[:path.index(iteration) + 1])
    loop = dict(index=sample["index"], nodes=outputs.get(local, {}))
    if not parent.get("conditional") and "item" in sample:
        loop["item"] = sample["item"]
    return {"loop": loop}


def debug_context(engine, run_id, execution_id=None):
    run = engine.run_service.get_run(run_id)
    target = None
    context = dict(input=run["input"], run=dict(id=run_id, parent_id=run["parent_run_id"]), nodes={})
    warnings = []
    with engine.db.read() as conn:
        scheduled = conn.execute(text("SELECT scheduled_for FROM runs WHERE run_id=:rid"),
                                 {"rid": run_id}).scalar()
        if execution_id is not None:
            target = conn.execute(text(
                "SELECT * FROM node_executions WHERE run_id=:rid AND execution_id=:eid"
            ), {"rid": run_id, "eid": execution_id}).mappings().first()
            if not target:
                raise EngineError("EXECUTION_NOT_FOUND", "Execution does not belong to run", http_status=404)
            if target["attempt"] > 1:
                warnings.append("Only the retained attempt is available.")
        scope = target["scope_key"] if target else "root"
        # Do not infer causality from randomly generated execution IDs.
        query = "SELECT * FROM node_executions WHERE run_id=:rid AND completed_at IS NOT NULL"
        params = {"rid": run_id}
        if target:
            query += " AND completed_at<=:cutoff AND execution_id<>:eid"
            params.update(cutoff=target["created_at"], eid=execution_id)
        rows = conn.execute(text(query + " ORDER BY completed_at"), params).mappings()
        seen = set()
        outputs = {}
        for row in rows:
            key = row["scope_key"]
            if key != scope and not scope.startswith(key + "/"):
                continue
            if row["status"] != "success" or row["output_json"] is None:
                continue
            nid = row["node_id"]
            if nid in seen:
                warnings.append(f"Ambiguous output for {nid} omitted.")
                context["nodes"].pop(nid, None)
                continue
            seen.add(nid)
            context["nodes"][nid] = {"output": format_node_execution(row)["output"]}
            outputs.setdefault(key, {})[nid] = context["nodes"][nid]
    if scope != "root":
        context.update(_local_samples(engine, run_id, scope, outputs, warnings))
        warnings.append("Local loop state, branch and subflow context may require supplied samples.")
    return dict(run_id=run_id, task_id=run["task_id"], version=run["task_version"],
                definition_hash=run["definition_hash"], context=context,
                execution=format_node_execution(target) if target else None,
                clocks=dict(run_start=run["started_at"] or run["created_at"],
                            scheduled=ts_to_iso(scheduled),
                            node_start=ts_to_iso(target["started_at"]) if target else None),
                warnings=warnings, source="recorded_outputs")


def diagnostics(engine, run_id):
    run = engine.run_service.get_run(run_id)
    with engine.db.read() as conn:
        active = conn.execute(text("""
            SELECT n.node_id,n.execution_id,n.scope_key,n.status,n.attempt,n.started_at,
                   j.available_at,j.requeued_reason,j.max_attempts
            FROM node_executions n LEFT JOIN execution_jobs j ON j.execution_id=n.execution_id
            WHERE n.run_id=:rid AND n.status IN ('pending','running','waiting','cancelling')
            ORDER BY n.created_at,n.execution_id
        """), {"rid": run_id}).mappings().all()
        failures = conn.execute(text("""
            SELECT node_id,execution_id,scope_key,status,attempt,completed_at
            FROM node_executions WHERE run_id=:rid AND status IN ('failed','timeout','interrupted')
            ORDER BY completed_at,execution_id LIMIT 1
        """), {"rid": run_id}).mappings().first()
    nodes = []
    for row in active:
        item = dict(row)
        available = item.pop("available_at")
        item["started_at"] = ts_to_iso(item["started_at"])
        retry = item["status"] == "pending" and item["requeued_reason"] == "retry"
        item["next_retry_at"] = ts_to_iso(available) if retry else None
        nodes.append(item)
    result = {key: run.get(key) for key in (
        "run_id", "task_id", "task_version", "status", "waiting_for", "waiting_reason",
        "error", "parent_run_id", "rerun_of", "started_at", "updated_at", "finished_at",
        "run_timeout_at", "response_committed", "response_committed_at", "response_status_code")}
    result["active_nodes"] = nodes
    result["first_failure"] = (dict(failures, completed_at=ts_to_iso(failures["completed_at"]))
                               if failures else None)
    return result
