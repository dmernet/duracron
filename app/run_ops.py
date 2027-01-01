"""Run operations (document 11): rerun, batch cancel, manual trigger, cron preview, node test."""
from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy import text

from app.audit import record_audit
from app.core.errors import (
    INVALID_REQUEST,
    NODE_NOT_FOUND,
    NODE_TEST_UNSUPPORTED,
    RUN_NOT_FOUND,
    RUN_NOT_RERUNNABLE,
    SCHEDULE_NOT_FOUND,
    TASK_VERSION_NOT_DRAFT,
    TASK_VERSION_NOT_FOUND,
    TEST_RUN_SIDE_EFFECT_FORBIDDEN,
    EngineError,
)
from app.core.utils import compact_json_bytes, json_loads, now_ts, ts_to_iso
from app.execution.interface import RunSubmission
from app.storage.database import DatabaseBackend

RERUNNABLE = {"success", "failed", "cancelled", "interrupted"}
NON_CANCELLABLE = {"success", "failed", "cancelled", "interrupted"}


def rerun_run(run_service: Any, task_service: Any, db: DatabaseBackend, run_id: str,
              input_data: Optional[Any] = None, *, actor: str = "anonymous",
              request_id: Optional[str] = None, idempotency_key: Optional[str] = None) -> dict:
    run = run_service.get_run(run_id)
    if run is None:
        raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])
    if run["status"] not in RERUNNABLE:
        raise EngineError(RUN_NOT_RERUNNABLE,
                          f"Run {run_id} is not in a rerunnable status (status={run['status']})",
                          details=[{"run_id": run_id, "status": run["status"]}])
    if input_data is None:
        input_data = json_loads(_run_input_json(db, run_id), {}) or {}
    result = run_service.create_run_from_task(
        run["task_id"], run["task_version"], input_data,
        trigger_source="api", trigger_ref=f"rerun:{run_id}",
        idempotency_scope="api" if idempotency_key else None,
        idempotency_key=idempotency_key,
        run_kind="production", triggered_by=actor, rerun_of=run_id,
        audit=(actor, request_id, "RUN_RERUN"),
    )
    return result


def _run_input_json(db: DatabaseBackend, run_id: str) -> Optional[str]:
    with db.read() as conn:
        row = conn.execute(text("SELECT input_json FROM runs WHERE run_id=:rid"), {"rid": run_id}).fetchone()
    return row._mapping["input_json"] if row is not None else None


def batch_cancel(run_service: Any, db: DatabaseBackend, run_ids: list[str], *,
                 actor: str = "anonymous", request_id: Optional[str] = None) -> dict:
    results = []
    for rid in run_ids:
        run = run_service.get_run(rid)
        if run is None:
            results.append({"run_id": rid, "success": False, "status": None,
                            "error": {"code": "RUN_NOT_FOUND", "message": f"Run not found: {rid}", "details": []}})
            continue
        if run["status"] in NON_CANCELLABLE:
            results.append({"run_id": rid, "success": False, "status": run["status"],
                            "error": {"code": "RUN_ALREADY_TERMINAL", "message": "Run is terminal or resumable",
                                      "details": []}})
            continue
        if run["status"] == "cancelling":
            results.append({"run_id": rid, "success": True, "status": "cancelling", "error": None})
            continue
        try:
            cancelled = run_service.cancel_run(rid, audit=(actor, request_id))
        except EngineError as exc:
            if exc.code == "RUN_ALREADY_TERMINAL":
                results.append({"run_id": rid, "success": False, "status": run["status"],
                                "error": {"code": "RUN_ALREADY_TERMINAL", "message": "Run is terminal or resumable",
                                          "details": []}})
                continue
            raise
        results.append({"run_id": rid, "success": True, "status": cancelled.get("status"), "error": None})
    return {"results": results}


def manual_schedule_run(schedule_service: Any, db: DatabaseBackend, schedule_id: str,
                        input_data: Optional[Any] = None, *, actor: str = "anonymous",
                        request_id: Optional[str] = None, idempotency_key: Optional[str] = None) -> dict:
    sched = schedule_service.get_schedule(schedule_id)
    if sched is None:
        raise EngineError(SCHEDULE_NOT_FOUND, f"Schedule not found: {schedule_id}",
                          details=[{"schedule_id": schedule_id}])
    if input_data is None:
        input_data = sched.get("input") or {}
    result = schedule_service.run_service.create_run_from_task(
        sched["task_id"], sched["task_version"], input_data,
        trigger_source="schedule", trigger_ref=schedule_id,
        idempotency_scope="api" if idempotency_key else None,
        idempotency_key=idempotency_key,
        run_kind="production", triggered_by=f"schedule:{schedule_id}:manual",
        audit=(actor, request_id, "SCHEDULE_RUN"),
    )
    return result


def cron_preview(settings: Any, cron_expression: str, timezone: str = "UTC",
                 count: int = 5, from_ts: Optional[float] = None) -> dict:
    from datetime import datetime, timezone as dt_timezone
    from zoneinfo import ZoneInfo
    from croniter import croniter

    try:
        tz = ZoneInfo(timezone)
    except Exception as exc:  # noqa: BLE001
        raise EngineError("SCHEDULE_INVALID", f"Unknown timezone: {timezone}",
                          details={"field": "timezone"})
    base = datetime.fromtimestamp(from_ts if from_ts is not None else now_ts(), tz=tz)
    try:
        it = croniter(cron_expression, base)
    except Exception as exc:  # noqa: BLE001
        raise EngineError("SCHEDULE_INVALID_CRON", f"Invalid cron expression: {exc}",
                          details={"field": "cron_expression"})
    horizon = base.timestamp() + 5 * 365 * 86400
    times = []
    truncated = False
    while len(times) < count:
        nxt = it.get_next(datetime)
        if nxt.tzinfo is None:
            nxt = nxt.replace(tzinfo=tz)
        ts = nxt.timestamp()
        if ts > horizon:
            truncated = True
            break
        times.append(ts)
    if not times:
        raise EngineError("SCHEDULE_INVALID_CRON", "Cron expression never fires within the horizon",
                          details={"reason": "never_fires"})
    utc_times = [datetime.fromtimestamp(t, tz=dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") for t in times]
    return {"next_fire_times": utc_times, "count": len(utc_times), "truncated": truncated}


def route_test(engine: Any, route_id: str, body: dict) -> dict:
    """Simulate a Route request mapping + schema validation (document 12 section 4)."""
    from app.task_engine.schema import validate_schema

    route = engine.route_service.get_route(route_id)
    if route is None:
        raise EngineError("ROUTE_NOT_FOUND", f"Route not found: {route_id}", details=[{"route_id": route_id}])
    sim_body = body.get("body")
    sim_query = body.get("query") or {}
    sim_headers = body.get("headers") or {}
    request_ctx = {
        "body": sim_body, "query": sim_query, "headers": sim_headers,
        "path_params": {"route_path": route["path"]},
        "method": route["http_method"], "path": f"/webhooks/{route['path']}",
        "route": {"route_id": route_id},
    }
    config = route.get("config") or {}
    auth_type = (config.get("auth") or {}).get("type", "none")
    errors: list[dict] = []
    mapped_input = None
    input_valid = False
    would_accept = False
    try:
        mapped_input = engine.route_service.build_webhook_input(route, request_ctx)
    except EngineError as exc:
        errors.append({"field": "input_mapping", "code": "INPUT_MAPPING_INVALID", "message": exc.message})
    task_status = None
    if mapped_input is not None:
        tv = engine.task_service.get_version_row(route["task_id"], route["task_version"])
        if tv is None:
            task_status = None
        else:
            task_status = tv["status"]
            if tv["status"] not in ("draft", "published"):
                input_valid = False
                errors.append({"field": "task", "code": "TASK_VERSION_NOT_PUBLISHED",
                               "message": f"Bound task version is {tv['status']}"})
            else:
                definition = json_loads(tv["definition_json"], {})
                schema = definition.get("input_schema") or {}
                schema_errors = validate_schema(schema, mapped_input)
                if schema_errors:
                    input_valid = False
                    for e in schema_errors:
                        errors.append({"field": e, "code": "INPUT_SCHEMA_VIOLATION", "message": e})
                else:
                    input_valid = True
        if input_valid and task_status in ("draft", "published"):
            would_accept = True
    return {
        "would_accept": would_accept,
        "mapped_input": mapped_input,
        "input_valid": input_valid,
        "errors": errors,
        "route": {"route_id": route["route_id"], "path": route["path"],
                  "http_method": route["http_method"], "enabled": route["enabled"]},
        "task": {"task_id": route["task_id"], "task_version": route["task_version"],
                 "status": task_status},
        "auth_type": auth_type,
        "rate_limited": False,
    }


def create_test_run(engine, task_id, version, input_data, allow_side_effects, *, actor="anonymous", request_id=None):
    """Create a draft test Run (document 11 section 3)."""
    from app.core.errors import TASK_VALIDATION_ERROR
    from app.task_engine.parser import parse_definition
    from app.task_engine.validator import validate_task_publish

    from app.runs.service import validate_run_input, validate_run_schema
    input_data = validate_run_input(engine.settings, input_data)
    task_service = engine.task_service
    tv = task_service.get_version_row(task_id, version)
    if tv is None:
        raise EngineError(TASK_VERSION_NOT_FOUND, f"Task version not found: {task_id}@{version}",
                          details=[{"task_id": task_id, "version": version}])
    if tv["status"] != "draft":
        raise EngineError(TASK_VERSION_NOT_DRAFT,
                          f"Task version {task_id}@{version} is not a draft (status={tv['status']})",
                          details=[{"task_id": task_id, "version": version, "status": tv["status"]}])
    raw = json_loads(tv["definition_json"], {})
    errors = validate_task_publish(
        raw, resolve_method=engine.registry.resolve_for_new_run,
        get_task_version=task_service._version_row_for_validation,
        stream_limits=engine.settings.stream_limits, max_subflow_depth=engine.settings.max_subflow_depth,
    )
    if errors:
        raise EngineError(TASK_VALIDATION_ERROR, "Task publish validation failed", details=errors)
    ref_errors = task_service._reference_findings(raw, require_exist=True)
    if ref_errors:
        raise EngineError(TASK_VALIDATION_ERROR, "Task publish validation failed", details=ref_errors)
    # side-effect opt-in check
    defn = parse_definition(raw)
    validate_run_schema(defn, task_id, version, input_data)
    from app.execution.interface import definition_uses_live_streams, require_stream_capability
    if definition_uses_live_streams(defn):
        require_stream_capability(engine.backend)
    offending = []
    for node in defn.method_nodes():
        cfg = node.get("config") or {}
        m = engine.registry.get_method_row(cfg.get("method_id"), cfg.get("method_version"))
        if m is not None and m.get("side_effect"):
            offending.append(node["node_id"])
    if offending and not allow_side_effects:
        raise EngineError(TEST_RUN_SIDE_EFFECT_FORBIDDEN,
                          "Task contains side-effecting methods; set allow_side_effects=true to run",
                          details={"node_ids": sorted(offending)})
    snapshot = engine.registry.build_dependency_snapshot(
        task_id, version, tv["definition_hash"], defn.method_refs()
    )
    from app.functions.registry import bind
    with engine.db.read() as conn:
        snapshot["functions"]=bind(conn,raw)
    submission = RunSubmission(
        task_id=task_id, task_version=version, trigger_source="api",
        trigger_ref=f"test:{request_id or ''}", input=input_data, definition=defn,
        definition_hash=tv["definition_hash"], dependency_snapshot=snapshot,
        run_kind="test", triggered_by=actor, draft_revision=tv["revision"],
        audit=(actor, request_id, "TASK_TEST_RUN"),
    )
    result = engine.backend.submit_run(submission)
    from app.runs.service import format_run
    result["run"] = format_run(result.get("run"))
    return result


def node_test(engine: Any, task_id: str, version: str, node_id: str, body: dict, *,
              actor: str = "anonymous", request_id: Optional[str] = None) -> dict:
    """Single-node synchronous debug execution (document 11 section 4)."""
    task_service = engine.task_service
    tv = task_service.get_version_row(task_id, version)
    if tv is None:
        raise EngineError(TASK_VERSION_NOT_FOUND, f"Task version not found: {task_id}@{version}",
                          details=[{"task_id": task_id, "version": version}])
    definition = json_loads(tv["definition_json"], {})
    return run_method_test(engine, definition, node_id, body, actor=actor, request_id=request_id)


def run_method_test(engine: Any, definition: dict, node_id: str, body: dict, *,
                           actor: str, request_id: Optional[str], unsaved: bool = False,
                           sample_instant: Optional[float] = None) -> dict:
    """Shared synchronous method test for a stored or draft-validated definition."""
    task_id, version = definition["task_id"], definition["version"]
    from app.core.errors import METHOD_DISABLED, METHOD_VERSION_NOT_FOUND
    from app.methods.base import MethodBusinessError, MethodContext, MethodExecutionError, MethodResult
    from app.task_engine.parser import parse_definition
    from app.task_engine.schema import validate_schema

    defn = parse_definition(definition)
    node = defn.nodes.get(node_id)
    if node is None:
        raise EngineError(NODE_NOT_FOUND, f"Node not found: {node_id}", details=[{"node_id": node_id}])
    if node.get("node_type") != "method":
        raise EngineError(NODE_TEST_UNSUPPORTED, f"Node test only supports method nodes (got {node.get('node_type')})",
                          details=[{"node_id": node_id}])
    cfg = node.get("config") or {}
    method_id = cfg.get("method_id")
    method_version = cfg.get("method_version")
    row = engine.registry.get_method_row(method_id, method_version)
    if row is None:
        raise EngineError(METHOD_VERSION_NOT_FOUND, f"Method version not found: {method_id}@{method_version}")
    if row["status"] != "available":
        raise EngineError(METHOD_DISABLED, f"Method {method_id}@{method_version} is not available")
    if row.get("side_effect") and not body.get("allow_side_effects"):
        raise EngineError(TEST_RUN_SIDE_EFFECT_FORBIDDEN,
                          "Method is side-effecting; set allow_side_effects=true",
                          details={"node_ids": [node_id]})

    from app.execution.resolve import resolve_method_inputs
    from app.task_engine.expressions import resolve_value, validate_value_refs

    context = body.get("context", {})
    inputs = body.get("inputs", cfg.get("inputs", {}))
    roots = ("input", "nodes", "loop", "subflow", "parallel")
    if sample_instant is not None:
        roots = (*roots, "run")
    if not isinstance(context, dict) or any(
        key not in roots or not isinstance(value, dict) for key, value in context.items()
    ):
        raise EngineError(INVALID_REQUEST, "Invalid node test context")
    if not isinstance(inputs, dict):
        raise EngineError(INVALID_REQUEST, "Node test inputs must be an object")
    errors = validate_value_refs(inputs)
    if errors:
        raise EngineError(INVALID_REQUEST, errors[0][2], details=[{"field": errors[0][0]}])
    root = ({key: context.get(key, {}) for key in roots} if sample_instant is None
            else {"input": {}, "nodes": {}, **context})
    dc1 = (defn.settings or {}).get("expression_language") == "dc1"
    if dc1:
        import time as _time
        from app.functions.language import Evaluation, check_materialized
        from app.functions.registry import bind, outside_transaction

        class _NodeTestHost:
            def __init__(self, registry):
                self.registry = registry

            @outside_transaction
            def resolve(self, payload, refs):
                return resolve_value(payload, refs)

        with engine.db.read() as conn:
            bindings = {f["function_id"]: f for f in bind(conn, definition)}
        instant = sample_instant if sample_instant is not None else _time.time()
        root.update({
            "_dc1": Evaluation({**defn.settings, "_bindings": bindings}, instant),
            "instant": instant,
        })
        resolve_inputs = _NodeTestHost(engine.registry).resolve
    else:
        resolve_inputs = resolve_value
    try:
        selected = resolve_inputs(inputs, root)
        if dc1:
            check_materialized(inputs, selected)
        resolved_input, redaction, secret_refs = resolve_method_inputs(
            selected, engine.secret_service, engine.artifact_service)
    except (EngineError, MethodBusinessError) as exc:
        return {"status": "failed", "output": None,
                "error": {"code": exc.code, "message": exc.message, "failure_class": "business_error"},
                "duration_ms": 0, "logs": []}
    schema_errors = validate_schema(row.get("input_schema") or {}, resolved_input)
    if schema_errors:
        raise EngineError("METHOD_INPUT_INVALID", "Method input validation failed",
                          details=[{"field": e} for e in schema_errors])
    timeout = min(
        int(engine.settings.node_test_timeout_seconds),
        float(cfg.get("timeout") or row.get("timeout") or engine.settings.node_test_timeout_seconds),
        float(row.get("timeout") or engine.settings.node_test_timeout_seconds),
    )
    import asyncio
    import time as _time
    from app.core.errors import NODE_TEST_TIMEOUT
    from app.execution.resolve import redact_value
    from app.methods.base import normalize_method_output
    from app.plugins.backend import invoke_plugin
    logs = []
    log_bytes = 0

    def log(level, msg, tokens):
        nonlocal log_bytes
        cap = engine.settings.node_log_max_bytes
        if log_bytes > cap:
            return
        message = str(redact_value(msg, tokens))
        log_bytes += len(message.encode())
        if log_bytes > cap:
            from app.observability import TRUNCATED_MARKER
            level, message = "error", TRUNCATED_MARKER
        logs.append({"level": level, "message": message})

    import uuid
    ctx = MethodContext(
        node_test_request_id=uuid.uuid4().hex,
        run_id="", node_id=node_id, execution_id=f"nodetest:{node_id}", timeout=timeout,
        asset_settings=engine.settings,
        stage_artifact=None,
        open_artifact_reader=lambda aid:engine.artifact_service.open_reader(None,aid),
        task_id=task_id, task_version=version,
        node_log_sink=log,
        secret_resolver=engine.secret_service.resolve,
        artifact_reader=engine.artifact_service.read,
        artifact_storer=lambda n, d, ct="application/octet-stream": engine.artifact_service.store(
            n, d, ct, node_id=node_id, created_by=actor),
    )
    ctx.redaction.update(redaction)
    ctx.secret_refs.extend(secret_refs)
    resolved = engine.registry.resolve_for_frozen_run({
        "method_id": method_id, "method_version": method_version,
        "provider_type": row["provider_type"], "provider_id": row["provider_id"],
        "provider_version": row["provider_version"],
    })

    async def execute():
        if resolved.provider_type == "builtin":
            return normalize_method_output(await resolved.executor.execute(ctx, resolved_input))
        return await invoke_plugin(engine.plugin_backend, resolved.executor, ctx, resolved_input)

    started = _time.monotonic()
    expired = False
    manager = engine.db.workdirs
    ctx.work_scope = manager.issue(("_node_tests",ctx.node_test_request_id))
    try:
        with engine.backend.node_test_slot():
            outcome = asyncio.run(asyncio.wait_for(execute(), timeout))
        if outcome.status == "success":
            output = outcome.output if outcome.output is not None else {}
            if validate_schema(row.get("output_schema") or {}, output):
                raise MethodExecutionError("METHOD_OUTPUT_INVALID", "Method output validation failed")
            if compact_json_bytes(output) > engine.settings.max_inline_output_bytes:
                raise MethodBusinessError("NODE_OUTPUT_TOO_LARGE", "Node output exceeds inline budget")
            result = {"status": "success", "output": output}
        else:
            error = outcome.error or {}
            result = {"status": outcome.status if outcome.status in ("timeout", "cancelled") else "failed",
                      "output": None, "error": {"code": error.get("code", "METHOD_EXECUTION_ERROR"),
                      "message": error.get("message", "Method failed"), "failure_class": outcome.status}}
    except EngineError:
        raise
    except asyncio.TimeoutError:
        expired = True
        ctx.cancel_event.set()
        result = {"status": "timeout"}
    except MethodBusinessError as exc:
        result = {"status": "failed", "output": None,
                  "error": {"code": exc.code, "message": exc.message, "failure_class": "business_error"}}
    except MethodExecutionError as exc:
        result = {"status": "failed", "output": None,
                  "error": {"code": exc.code, "message": exc.message, "failure_class": "execution_error"}}
    except Exception as exc:  # noqa: BLE001
        result = {"status": "failed", "output": None,
                  "error": {"code": "SCRIPT_FAILED", "message": f"{type(exc).__name__}: {exc}",
                            "failure_class": "execution_error"}}
    finally:
        manager.retire(ctx.work_scope.key)
        ctx.work_scope.release()
    duration_ms = int((_time.monotonic() - started) * 1000)
    try:
        with engine.db.transaction() as conn:
            record_audit(conn, actor, request_id, "TASK_NODE_TEST", "unsaved_definition" if unsaved else "task_version",
                         f"{task_id}@{version}", version,
                         detail={"node_id": node_id, "status": result["status"], "duration_ms": duration_ms,
                                 "allow_side_effects": bool(body.get("allow_side_effects"))})
    except Exception:
        from app.core.logging import get_logger
        get_logger("node_test").exception("Failed to audit node test %s", node_id)
    if expired:
        raise EngineError(NODE_TEST_TIMEOUT, "Node test exceeded its deadline")
    return redact_value({"status": result["status"], "output": result.get("output"), "error": result.get("error"),
                         "duration_ms": duration_ms, "logs": logs}, ctx.redaction)
