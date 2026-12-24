"""Dependency introspection endpoints (document 09)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import ok, parse_pagination, require_admin
from app.core.errors import INVALID_REQUEST, EngineError
from app.introspection import (
    method_version_usages,
    plugin_version_usages,
    task_version_diff,
    version_dependencies,
)

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


@router.get("/tasks/{task_id}/versions/{version}/diff", tags=["tasks"])
async def diff_version(task_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    against = request.query_params.get("against")
    if not against:
        raise EngineError(INVALID_REQUEST, "Query parameter 'against' is required",
                          details=[{"field": "against"}])
    return ok(await _call(task_version_diff, engine.db, task_id, version, against))


@router.get("/tasks/{task_id}/versions/{version}/dependencies", tags=["tasks"])
async def dependencies(task_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(version_dependencies, engine.db, engine.registry, task_id, version))


@router.get("/methods/{method_id}/versions/{version}/usages", tags=["methods"])
async def method_usages(method_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    status_filter = request.query_params.get("status")
    task_id = request.query_params.get("task_id")
    return ok(await _call(method_version_usages, engine.db, engine.registry, method_id, version,
                          status_filter=status_filter, task_id=task_id, page=page, page_size=page_size))


@router.get("/plugins/{plugin_id}/versions/{version}/usages", tags=["plugins"])
async def plugin_usages(plugin_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(plugin_version_usages, engine.db, plugin_id, version))
