"""Legacy (unprefixed) endpoints that differ from their /api/v1 representation.

Document 05 section 4.1 carves out one exception: ``GET /runs/{run_id}/events``
keeps its core paginated shape, while ``GET /api/v1/runs/{run_id}/events``
(document 08) uses the cursor shape. This router hosts that legacy endpoint only.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import ok, parse_pagination, require_admin

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


@router.get("/runs/{run_id}/events", tags=["runs"])
async def list_run_events_legacy(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    return ok(await _call(engine.run_service.list_run_events, run_id, page=page, page_size=page_size))
