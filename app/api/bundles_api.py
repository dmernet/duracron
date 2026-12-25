"""Capability bundle endpoints (document 16)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import ok, read_json_object, require_admin
from app.api.middleware import get_actor, get_request_id
from app.core.errors import INVALID_REQUEST, EngineError

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio

    return await asyncio.to_thread(fn, *args, **kwargs)


async def _prune_body(request: Request, apply=False):
    body = await read_json_object(request, allow_empty=True, error_code=INVALID_REQUEST)
    if set(body) - ({"include", "prune", "plan_id"} if apply else {"include", "prune"}):
        raise EngineError(INVALID_REQUEST, "Unknown field(s)", details=[])
    prune = body.get("prune", False)
    if not isinstance(prune, bool):
        raise EngineError(INVALID_REQUEST, "prune must be a boolean", details=[{"field": "prune"}])
    return body


@router.get("/plugins/{plugin_id}/versions/{version}/resources", tags=["plugins"])
async def declared_resources(plugin_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.bundle_service.declared_resources, plugin_id, version))


@router.post("/plugins/{plugin_id}/versions/{version}/resources/preview", tags=["plugins"])
async def preview_resources(plugin_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    prune = await _prune_body(request)
    return ok(
        await _call(engine.bundle_service.preview, plugin_id, version, actor=get_actor(request), **prune)
    )


@router.post("/plugins/{plugin_id}/versions/{version}/resources/apply", tags=["plugins"])
async def apply_resources(plugin_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    prune = await _prune_body(request, True)
    result = await _call(
        engine.bundle_service.apply,
        plugin_id,
        version,
        **prune,
        actor=get_actor(request),
        request_id=get_request_id(request),
    )
    return ok(
        result,
        201
        if result["summary"]["create"] or result["summary"]["update"] or any(item["action"] == "remove" for item in result["items"])
        else 200,
    )


@router.get("/bundle-operations/{op}")
async def operation(request: Request, op: str):
    row = await _call(_engine(request).bundle_service.plans.get, op)
    row.pop("snapshot_json")
    return ok(row)


@router.post("/bundle-operations/{op}/retry")
async def retry_operation(request: Request, op: str):
    return ok(await _call(_engine(request).bundle_service.plans.retry, op))
