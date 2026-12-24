"""Statistics, metrics, and retention endpoints (document 15)."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from app.api.common import ok, require_admin
from app.core.errors import NOT_FOUND, UNAUTHORIZED, EngineError
from app.stats import compute_stats, render_metrics

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(fn, *args, **kwargs)


@router.get("/stats", tags=["stats"])
async def stats(request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(compute_stats, engine.db, engine.settings, engine.worker_pool))


# ---------------------------------------------------------------------------
# Unversioned metrics endpoint (separate router without admin dependency)
# ---------------------------------------------------------------------------
metrics_router = APIRouter()


@metrics_router.get("/metrics", tags=["metrics"])
async def metrics(request: Request) -> Any:
    engine = _engine(request)
    if not engine.settings.metrics_enabled:
        raise EngineError(NOT_FOUND, "Metrics are disabled", details=[])
    if not engine.settings.metrics_public:
        token = engine.settings.admin_token
        if token:
            import secrets
            header = request.headers.get("authorization") or ""
            scheme, _, provided = header.partition(" ")
            if scheme.lower() != "bearer" or not secrets.compare_digest(provided.strip(), token):
                raise EngineError(UNAUTHORIZED, "Missing or invalid admin token", details=[])
    text_value = await _call(render_metrics, engine.db, engine.settings)
    return Response(content=text_value, media_type="text/plain; version=0.0.4; charset=utf-8")
