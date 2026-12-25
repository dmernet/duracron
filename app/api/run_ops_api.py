"""Run operation endpoints (document 11): rerun, batch cancel, node test, manual trigger, cron preview."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import ok, read_json_object, require_admin
from app.api.common import optional_bool
from app.api.middleware import get_actor, get_request_id
from app.core.errors import INVALID_REQUEST, EngineError
from app.core.utils import iso_to_ts
from app.run_ops import batch_cancel, cron_preview, manual_schedule_run, node_test, rerun_run, route_test

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


def _idem_key(request: Request) -> Any:
    key = request.headers.get("idempotency-key")
    if key is not None:
        key = key.strip()
        if not key:
            return None
        if len(key) > 255:
            raise EngineError(INVALID_REQUEST, "Idempotency-Key must be at most 255 characters",
                              details=[{"header": "Idempotency-Key"}])
    return key


@router.post("/tasks/{task_id}/versions/{version}/nodes/{node_id}/test", tags=["tasks"])
async def test_node(task_id: str, version: str, node_id: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_object(request, allow_empty=True, error_code=INVALID_REQUEST)
    allowed = {"context", "inputs", "allow_side_effects"}
    unknown = sorted(set(body.keys()) - allowed)
    if unknown:
        raise EngineError(INVALID_REQUEST, f"Unknown field(s): {', '.join(unknown)}",
                          details=[{"field": k} for k in unknown])
    optional_bool(body, "allow_side_effects")
    return ok(await _call(node_test, engine, task_id, version, node_id, body,
                          actor=get_actor(request), request_id=get_request_id(request)))


@router.post("/runs/{run_id}/rerun", tags=["runs"])
async def rerun(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_object(request, allow_empty=True, error_code=INVALID_REQUEST)
    if body and "input" not in body:
        raise EngineError(INVALID_REQUEST, "Unknown rerun field(s)", details=[])
    input_data = body.get("input") if body else None
    result = await _call(rerun_run, engine.run_service, engine.task_service, engine.db, run_id,
                         input_data, actor=get_actor(request), request_id=get_request_id(request),
                         idempotency_key=_idem_key(request))
    duplicate = bool(result.get("duplicate"))
    data = {"run": result.get("run"), "duplicate": duplicate, "idempotency": result.get("idempotency")}
    return ok(data, 200 if duplicate else 201)


@router.post("/runs/batch-cancel", tags=["runs"])
async def batch_cancel_runs(request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_object(request, error_code=INVALID_REQUEST)
    run_ids = body.get("run_ids")
    if not isinstance(run_ids, list) or not (1 <= len(run_ids) <= 100):
        raise EngineError(INVALID_REQUEST, "run_ids must be an array of 1 to 100 unique strings",
                          details=[{"field": "run_ids"}])
    if any(not isinstance(x, str) or not x for x in run_ids):
        raise EngineError(INVALID_REQUEST, "run_ids entries must be non-empty strings",
                          details=[{"field": "run_ids"}])
    if len(set(run_ids)) != len(run_ids):
        raise EngineError(INVALID_REQUEST, "run_ids must not contain duplicates",
                          details=[{"field": "run_ids"}])
    if any(k != "run_ids" for k in body):
        raise EngineError(INVALID_REQUEST, "Unknown field(s)", details=[])
    return ok(await _call(batch_cancel, engine.run_service, engine.db, run_ids,
                          actor=get_actor(request), request_id=get_request_id(request)))


@router.post("/schedules/{schedule_id}/run", tags=["schedules"])
async def run_schedule_now(schedule_id: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_object(request, allow_empty=True, error_code=INVALID_REQUEST)
    if body and "input" not in body:
        raise EngineError(INVALID_REQUEST, "Unknown field(s)", details=[])
    input_data = body.get("input") if body else None
    result = await _call(manual_schedule_run, engine.schedule_service, engine.db, schedule_id,
                         input_data, actor=get_actor(request), request_id=get_request_id(request),
                         idempotency_key=_idem_key(request))
    duplicate = bool(result.get("duplicate"))
    data = {"run": result.get("run"), "duplicate": duplicate, "idempotency": result.get("idempotency")}
    return ok(data, 200 if duplicate else 201)


@router.post("/cron/preview", tags=["schedules"])
async def cron_preview_endpoint(request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_object(request, error_code=INVALID_REQUEST)
    allowed = {"cron_expression", "timezone", "count", "from"}
    unknown = sorted(set(body.keys()) - allowed)
    if unknown:
        raise EngineError(INVALID_REQUEST, f"Unknown field(s): {', '.join(unknown)}", details=[])
    if "cron_expression" not in body:
        raise EngineError(INVALID_REQUEST, "cron_expression is required", details=[{"field": "cron_expression"}])
    count = body.get("count", 5)
    if not isinstance(count, int) or isinstance(count, bool) or count < 1 or count > 50:
        raise EngineError(INVALID_REQUEST, "count must be an integer 1-50", details=[{"field": "count"}])
    from_ts = None
    if body.get("from"):
        from_ts = iso_to_ts(body["from"])
        if from_ts is None:
            raise EngineError(INVALID_REQUEST, "from must be a valid RFC 3339 timestamp",
                              details=[{"field": "from"}])
    return ok(await _call(cron_preview, engine.settings, body["cron_expression"],
                          body.get("timezone", "UTC"), count, from_ts))


@router.post("/routes/{route_id}/test", tags=["routes"])
async def test_route(route_id: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_object(request, allow_empty=True, error_code=INVALID_REQUEST)
    allowed = {"body", "query", "headers"}
    unknown = sorted(set(body.keys()) - allowed)
    if unknown:
        raise EngineError(INVALID_REQUEST, f"Unknown field(s): {', '.join(unknown)}", details=[])
    return ok(await _call(route_test, engine, route_id, body))
