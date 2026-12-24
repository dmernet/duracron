"""Test runner endpoints for the debug console."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import ok, read_json_object, require_admin
from app.api.middleware import get_actor
from app.core.errors import INVALID_REQUEST, EngineError

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


@router.get("/testing/tests", tags=["testing"])
async def list_tests(request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.test_runner.list_tests))


@router.post("/testing/run", tags=["testing"])
async def run_test(request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_object(request, error_code=INVALID_REQUEST)
    test_id = body.get("test_id")
    if not isinstance(test_id, str) or not test_id:
        raise EngineError(INVALID_REQUEST, "test_id is required", details=[{"field": "test_id"}])
    return ok(await _call(engine.test_runner.run, test_id, actor=get_actor(request)), 202)


@router.get("/testing/runs", tags=["testing"])
async def list_runs(request: Request) -> Any:
    engine = _engine(request)
    test_id = request.query_params.get("test_id")
    limit = request.query_params.get("limit", "100")
    try:
        limit_i = int(limit)
    except ValueError:
        raise EngineError(INVALID_REQUEST, "limit must be an integer", details=[{"field": "limit"}])
    return ok(await _call(engine.test_runner.list_runs, test_id=test_id, limit=limit_i))


@router.get("/testing/runs/{run_id}", tags=["testing"])
async def get_run(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.test_runner.get_run, run_id))
