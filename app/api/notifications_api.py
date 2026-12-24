"""Event subscription and notification delivery endpoints (document 13)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import enforce_if_match, ok, parse_cursor, parse_if_match, parse_pagination, require_admin
from app.api.middleware import get_actor, get_request_id
from app.core.errors import INVALID_REQUEST, EngineError

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


async def _body(request: Request) -> dict:
    from app.api.common import read_json_body
    raw = await read_json_body(request, allow_empty=True, error_code=INVALID_REQUEST)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise EngineError(INVALID_REQUEST, "Request body must be a JSON object", details=[])
    return raw


@router.post("/event-subscriptions", tags=["subscriptions"])
async def create_subscription(request: Request) -> Any:
    engine = _engine(request)
    body = await _body(request)
    return ok(await _call(engine.notification_service.create_subscription, body,
                          actor=get_actor(request), request_id=get_request_id(request)), 201)


@router.get("/event-subscriptions", tags=["subscriptions"])
async def list_subscriptions(request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    return ok(await _call(engine.notification_service.list_subscriptions, page=page, page_size=page_size))


@router.get("/event-subscriptions/{subscription_id}", tags=["subscriptions"])
async def get_subscription(subscription_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.notification_service.get_subscription, subscription_id))


@router.put("/event-subscriptions/{subscription_id}", tags=["subscriptions"])
async def update_subscription(subscription_id: str, request: Request) -> Any:
    engine = _engine(request)
    body = await _body(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.notification_service.update_subscription, subscription_id, body,
                          actor=get_actor(request), request_id=get_request_id(request), if_match=if_match))


@router.delete("/event-subscriptions/{subscription_id}", tags=["subscriptions"])
async def delete_subscription(subscription_id: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    return ok(await _call(engine.notification_service.delete_subscription, subscription_id,
                          actor=get_actor(request), request_id=get_request_id(request), if_match=if_match))


@router.get("/event-subscriptions/{subscription_id}/deliveries", tags=["subscriptions"])
async def list_deliveries(subscription_id: str, request: Request) -> Any:
    engine = _engine(request)
    after_id, limit = parse_cursor(request, default_limit=50, maximum_limit=200)
    status = request.query_params.get("status")
    return ok(await _call(engine.notification_service.list_deliveries, subscription_id,
                          status=status, after_id=after_id, limit=limit))
