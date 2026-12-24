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
    return ok({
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
    })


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
