"""Secret store management endpoints (document 06)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import (
    enforce_if_match,
    ok,
    parse_if_match,
    parse_pagination,
    read_json_body,
    require_admin,
)
from app.api.middleware import get_actor, get_request_id

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


@router.post("/secrets", tags=["secrets"])
async def create_secret(request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_body(request)
    return ok(await _call(engine.secret_service.create_secret, body,
                          actor=get_actor(request), request_id=get_request_id(request)), 201)


@router.get("/secrets", tags=["secrets"])
async def list_secrets(request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    return ok(await _call(engine.secret_service.list_secrets, page=page, page_size=page_size))


@router.get("/secrets/{name}", tags=["secrets"])
async def get_secret(name: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.secret_service.get_secret_meta, name))


@router.put("/secrets/{name}", tags=["secrets"])
async def update_secret(name: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_body(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.secret_service.update_secret, name, body,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.delete("/secrets/{name}", tags=["secrets"])
async def delete_secret(name: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    return ok(await _call(engine.secret_service.delete_secret, name,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))
