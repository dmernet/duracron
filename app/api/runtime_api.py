"""Concurrency, queue, and scheduler control endpoints (document 10)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import ok, parse_cursor, require_admin
from app.api.middleware import get_actor, get_request_id
from app.core.errors import INVALID_REQUEST, EngineError
from app.runtime import (
    QUEUE_PAUSED,
    SCHEDULER_PAUSED,
    get_flag,
    list_scheduler_events,
    queue_info,
    set_flag,
)

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


async def _empty_body(request: Request) -> dict:
    from app.api.common import read_json_body
    raw = await request.body()
    if raw and raw.strip():
        import json
        body = json.loads(raw)
        if body != {}:
            raise EngineError(INVALID_REQUEST, "This endpoint accepts an empty body or {} only", details=[])
    return {}


@router.post("/queue/pause", tags=["queue"])
async def pause_queue(request: Request) -> Any:
    engine = _engine(request)
    await _empty_body(request)
    return ok(await _call(set_flag, engine.db, QUEUE_PAUSED, True,
                          actor=get_actor(request), request_id=get_request_id(request),
                          audit_action="QUEUE_PAUSE"))


@router.post("/queue/resume", tags=["queue"])
async def resume_queue(request: Request) -> Any:
    engine = _engine(request)
    await _empty_body(request)
    return ok(await _call(set_flag, engine.db, QUEUE_PAUSED, False,
                          actor=get_actor(request), request_id=get_request_id(request),
                          audit_action="QUEUE_RESUME"))


@router.get("/queue", tags=["queue"])
async def get_queue(request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(queue_info, engine.db, engine.settings, engine.worker_pool))


@router.post("/schedules/pause-all", tags=["schedules"])
async def pause_all_schedules(request: Request) -> Any:
    engine = _engine(request)
    await _empty_body(request)
    return ok(await _call(set_flag, engine.db, SCHEDULER_PAUSED, True,
                          actor=get_actor(request), request_id=get_request_id(request),
                          audit_action="SCHEDULE_PAUSE_ALL"))


@router.post("/schedules/resume-all", tags=["schedules"])
async def resume_all_schedules(request: Request) -> Any:
    engine = _engine(request)
    await _empty_body(request)
    return ok(await _call(set_flag, engine.db, SCHEDULER_PAUSED, False,
                          actor=get_actor(request), request_id=get_request_id(request),
                          audit_action="SCHEDULE_RESUME_ALL"))


@router.get("/schedules/{schedule_id}/events", tags=["schedules"])
async def schedule_events(schedule_id: str, request: Request) -> Any:
    engine = _engine(request)
    after_id, limit = parse_cursor(request, default_limit=50, maximum_limit=200)
    event_type = request.query_params.get("event_type")
    return ok(await _call(list_scheduler_events, engine.db, schedule_id,
                          event_type=event_type, after_id=after_id, limit=limit))
