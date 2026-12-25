"""Observability endpoints: node logs, event feeds, SSE streaming (document 08)."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.api.common import ok, parse_cursor, require_admin
from app.core.errors import INVALID_REQUEST, RUN_NOT_FOUND, EngineError
from app.observability import list_global_events, list_run_events

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(fn, *args, **kwargs)


def _parse_cursor_value(request: Request) -> Optional[int]:
    after_id = request.query_params.get("after_id")
    if after_id is not None:
        try:
            return int(after_id)
        except ValueError:
            raise EngineError(INVALID_REQUEST, "after_id must be an integer", details=[{"field": "after_id"}])
    last_event_id = request.headers.get("last-event-id")
    if last_event_id is not None:
        try:
            return int(last_event_id)
        except ValueError:
            raise EngineError(INVALID_REQUEST, "Last-Event-ID must be an integer", details=[{"header": "Last-Event-ID"}])
    return None


@router.get("/runs/{run_id}/logs", tags=["runs"])
async def run_logs(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    after_id, limit = parse_cursor(request, default_limit=100, maximum_limit=500)
    level = request.query_params.get("level")
    node_id = request.query_params.get("node_id")
    return ok(await _call(engine.log_service.list_run_logs, run_id,
                          after_id=after_id, limit=limit, level=level, node_id=node_id))


@router.get("/runs/{run_id}/events", tags=["runs"])
async def run_events_v1(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    after_id, limit = parse_cursor(request, default_limit=100, maximum_limit=500)
    event_type = request.query_params.get("event_type")
    node_id = request.query_params.get("node_id")
    return ok(await _call(list_run_events, engine.db, run_id,
                          after_id=after_id, event_type=event_type, node_id=node_id, limit=limit))


@router.get("/events", tags=["events"])
async def global_events(request: Request) -> Any:
    engine = _engine(request)
    after_id, limit = parse_cursor(request, default_limit=100, maximum_limit=500)
    event_type = request.query_params.get("event_type")
    run_id = request.query_params.get("run_id")
    task_id = request.query_params.get("task_id")
    since_raw = request.query_params.get("since")
    since = None
    if since_raw:
        from app.core.utils import iso_to_ts
        since = iso_to_ts(since_raw)
        if since is None:
            raise EngineError(INVALID_REQUEST, "Invalid 'since' timestamp", details=[{"field": "since"}])
    return ok(await _call(list_global_events, engine.db, after_id=after_id, event_type=event_type,
                          run_id=run_id, task_id=task_id, since=since, limit=limit))


# ---------------------------------------------------------------------------
# SSE streaming
# ---------------------------------------------------------------------------
def _sse_response(generator) -> StreamingResponse:
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/runs/{run_id}/events/stream", tags=["runs"])
async def run_events_stream(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    after_id = _parse_cursor_value(request)
    keepalive = int(engine.settings.event_sse_keepalive_seconds)

    def _run_status() -> Optional[str]:
        with engine.db.read() as conn:
            from sqlalchemy import text
            row = conn.execute(text("SELECT status FROM runs WHERE run_id=:rid"), {"rid": run_id}).fetchone()
        return row._mapping["status"] if row is not None else None

    status = await _call(_run_status)
    if status is None:
        raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])

    # Replay starts after latest existing item when no cursor present
    if after_id is None:
        latest = await _call(lambda: _latest_event_id(engine, run_id))
        after_id = latest

    async def gen():
        last_sent = after_id
        last_activity = time.time()
        while True:
            data = await _call(lambda: _replay_events(engine, run_id, last_sent))
            for item in data["items"]:
                yield f"id: {item['id']}\nevent: {item['event_type']}\ndata: {json.dumps(item)}\n\n"
                last_sent = item["id"]
                last_activity = time.time()
            st = await _call(_run_status)
            if st in ("success", "failed", "cancelled", "interrupted"):
                # final check for any remaining items then close
                final = await _call(lambda: _replay_events(engine, run_id, last_sent))
                for item in final["items"]:
                    yield f"id: {item['id']}\nevent: {item['event_type']}\ndata: {json.dumps(item)}\n\n"
                    last_sent = item["id"]
                if final["items"]:
                    continue
                return
            if len(data["items"]) == 500:
                continue
            if time.time() - last_activity >= keepalive:
                yield ": keepalive\n\n"
                last_activity = time.time()
            await asyncio.sleep(0.3)

    return _sse_response(gen())


@router.get("/runs/{run_id}/logs/stream", tags=["runs"])
async def run_logs_stream(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    after_id = _parse_cursor_value(request)
    keepalive = int(engine.settings.event_sse_keepalive_seconds)

    def _run_status() -> Optional[str]:
        with engine.db.read() as conn:
            from sqlalchemy import text
            row = conn.execute(text("SELECT status FROM runs WHERE run_id=:rid"), {"rid": run_id}).fetchone()
        return row._mapping["status"] if row is not None else None

    status = await _call(_run_status)
    if status is None:
        raise EngineError(RUN_NOT_FOUND, f"Run not found: {run_id}", details=[{"run_id": run_id}])

    if after_id is None:
        after_id = await _call(lambda: _latest_log_id(engine, run_id))

    async def gen():
        last_sent = after_id
        last_activity = time.time()
        while True:
            data = await _call(lambda: engine.log_service.list_run_logs(run_id, after_id=last_sent, limit=500))
            for item in data["items"]:
                yield f"id: {item['id']}\nevent: log\ndata: {json.dumps(item)}\n\n"
                last_sent = item["id"]
                last_activity = time.time()
            st = await _call(_run_status)
            if st in ("success", "failed", "cancelled", "interrupted"):
                final = await _call(lambda: engine.log_service.list_run_logs(run_id, after_id=last_sent, limit=500))
                for item in final["items"]:
                    yield f"id: {item['id']}\nevent: log\ndata: {json.dumps(item)}\n\n"
                    last_sent = item["id"]
                if final["items"]:
                    continue
                return
            if len(data["items"]) == 500:
                continue
            if time.time() - last_activity >= keepalive:
                yield ": keepalive\n\n"
                last_activity = time.time()
            await asyncio.sleep(0.3)

    return _sse_response(gen())


def _latest_event_id(engine: Any, run_id: str) -> Optional[int]:
    with engine.db.read() as conn:
        from sqlalchemy import text
        row = conn.execute(
            text("SELECT MAX(id) AS m FROM execution_events WHERE run_id=:rid"), {"rid": run_id}
        ).fetchone()
    return row._mapping["m"] or 0


def _latest_log_id(engine: Any, run_id: str) -> Optional[int]:
    with engine.db.read() as conn:
        from sqlalchemy import text
        row = conn.execute(text("SELECT MAX(id) AS m FROM node_logs WHERE run_id=:rid"), {"rid": run_id}).fetchone()
    return row._mapping["m"] or 0


def _replay_events(engine: Any, run_id: str, after_id: Optional[int]) -> dict:
    if after_id is None:
        return {"items": []}
    return list_run_events(engine.db, run_id, after_id=after_id, limit=500)
