"""Management API v1 endpoints introduced by document 05 (meta + audit).

These endpoints exist only under ``/api/v1`` (no legacy alias), following the
additive versioning rules of document 05 section 4.1.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import ok, parse_cursor, require_admin
from app.api.middleware import get_actor, get_request_id
from app.audit import list_audit
from app.core.config import ENGINE_API_VERSION
from app.core.logging import get_logger
from app.core.utils import now_ts, ts_to_iso

logger = get_logger("api")

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


@router.get("/meta", tags=["meta"])
async def get_meta(request: Request) -> Any:
    engine = _engine(request)
    s = engine.settings
    return ok(
        {
            "api_version": "1",
            "engine_version": getattr(engine, "engine_version", "current"),
            "engine_api_version": ENGINE_API_VERSION,
            "features": {
                "secrets": True,
                "node_logs": True,
                "sse": True,
                "signals": True,
                "artifacts": True,
                "notifications": True,
                "metrics": bool(s.metrics_enabled),
            },
        }
    )


@router.get("/audit", tags=["audit"])
async def get_audit(request: Request) -> Any:
    engine = _engine(request)
    after_id, limit = parse_cursor(request, default_limit=50, maximum_limit=500)
    filters = {}
    for key in ("actor", "action", "resource_type", "resource_id", "since", "until"):
        val = request.query_params.get(key)
        if val:
            filters[key] = val
    data = await _to_thread(list_audit, engine.db, filters=filters, after_id=after_id, limit=limit)
    return ok(data)


async def _to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio

    return await asyncio.to_thread(fn, *args, **kwargs)


@router.get("/functions")
def functions(request: Request):
    from app.functions.registry import catalog
    from app.api.common import parse_pagination

    page, size = parse_pagination(request)
    with _engine(request).db.read() as conn:
        from app.functions.registry import discovery
        rows = [discovery(row) for row in catalog(conn)]
    return ok(dict(items=rows[(page - 1) * size : page * size], total=len(rows), page=page, page_size=size))


@router.get("/functions/{function_id}/versions/{version}")
def function_version(request: Request, function_id: str, version: str):
    from app.functions.registry import catalog
    from app.core.errors import EngineError

    with _engine(request).db.read() as conn:
        for row in catalog(conn):
            if row["function_id"] == function_id and row["version"] == version:
                return ok(row)
    raise EngineError("FUNCTION_NOT_FOUND", "Unknown Function", http_status=404)


@router.post("/functions/preview")
async def preview_expression(request: Request):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.api.common import read_json_object
    from app.core.errors import EngineError
    from app.functions.builtin import NAMES, require
    from app.functions.language import Evaluation
    from app.functions.registry import calls
    from starlette.concurrency import run_in_threadpool

    body = await read_json_object(request)
    require(set(body) == {"expression", "input", "timezone", "instant"})
    expr = body["expression"]
    require(isinstance(expr, str) and len(expr) <= 8192 and isinstance(body["input"], dict))

    def evaluate():
        try:
            when = datetime.fromisoformat(body["instant"])
            require(when.tzinfo is not None)
            ZoneInfo(body["timezone"])
            require(all(fid in NAMES for fid, _ in calls(expr)), "FUNCTION_NOT_FOUND")
            evaluator = Evaluation({"expression_timezone": body["timezone"]}, when.timestamp())
            return evaluator.render(expr, {"input": body["input"]})
        except EngineError as exc:
            raise EngineError(exc.code, exc.message, details=exc.details, http_status=422) from exc
        except (TypeError, ValueError, KeyError, RecursionError, OverflowError) as exc:
            raise EngineError("EXPRESSION_VALUE_INVALID", "Invalid preview input") from exc

    return ok({"value": await run_in_threadpool(evaluate)})


@router.get("/functions/{function_id}/versions/{version}/usages")
def function_usages(request: Request, function_id: str, version: str):
    from app.api.common import parse_pagination
    from sqlalchemy import text

    page, size = parse_pagination(request)
    function_version(request, function_id, version)
    query = """ FROM task_version_dependencies d JOIN task_versions t ON t.id=d.task_version_id
                WHERE d.method_id=:id AND d.method_version=:version"""
    params = dict(id="@fn:" + function_id, version=version, size=size, offset=(page - 1) * size)
    with _engine(request).db.read() as conn:
        total = conn.scalar(text("SELECT count(*)" + query), params)
        rows = conn.execute(
            text(
                "SELECT t.task_id,t.version,t.status,t.definition_hash"
                + query
                + " ORDER BY t.task_id,t.version LIMIT :size OFFSET :offset"
            ),
            params,
        )
        return ok(dict(items=[dict(r) for r in rows.mappings()], total=total, page=page, page_size=size))
