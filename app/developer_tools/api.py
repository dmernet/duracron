"""Optional versioned management routes for editors and API clients."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from app.api.common import ok, require_admin
from app.api.middleware import get_actor, get_request_id
from app.core.errors import EngineError, INVALID_REQUEST
from . import history, inspectors, preview

router = APIRouter(tags=["developer-tools"], dependencies=[Depends(require_admin)])


class Source(BaseModel):
    """Supply an inline definition or the stored task_id and version pair."""
    model_config = ConfigDict(extra="forbid", strict=True)

    definition: dict | None = None
    task_id: str | None = None
    version: str | None = None


class Inspect(Source):
    node_id: str


class Validate(Source):
    mode: Literal["draft", "publish"] = "publish"


class Sample(Source):
    context: dict = Field(default_factory=dict)
    instant: str | None = Field(default=None, description="ISO 8601 with UTC offset")


class Preview(Sample):
    """Supply expression, template, or a node selection. No methods are executed."""
    node_id: str | None = None
    expression: str | None = None
    template: Any = None
    field: str | None = None
    expected_schema: dict | None = Field(default=None, alias="schema")
    timezone: str | None = None


class NodeTest(Sample):
    """Actually invoke one method. No Run or task version is created."""
    node_id: str
    inputs: dict | None = None
    execute: bool
    allow_side_effects: bool = False


async def call(request, fn, payload, *args):
    body = payload.model_dump(exclude_unset=True, by_alias=True)
    try:
        return ok(await run_in_threadpool(fn, request.app.state.engine, body, *args))
    except (ValueError, RecursionError, OverflowError) as exc:
        raise EngineError(INVALID_REQUEST, "Invalid or excessively nested value", http_status=422) from exc


@router.get("/functions")
def functions(request: Request, q: str = ""):
    return ok(inspectors.functions(request.app.state.engine, q))


@router.post("/inspect")
async def inspect_task(request: Request, body: Inspect):
    return await call(request, inspectors.inspect_task, body)


@router.post("/validate")
async def validate(request: Request, body: Validate):
    return await call(request, inspectors.validate, body)


@router.post("/preview")
async def preview_field(request: Request, body: Preview):
    return await call(request, preview.preview, body)


@router.post("/node-test")
async def node_test(request: Request, body: NodeTest):
    return await call(request, preview.test_node, body, get_actor(request), get_request_id(request))


@router.get("/runs/{run_id}/context")
def debug_context(request: Request, run_id: str, execution_id: str | None = None):
    return ok(history.debug_context(request.app.state.engine, run_id, execution_id))


@router.get("/runs/{run_id}/diagnostics")
def diagnostics(request: Request, run_id: str):
    return ok(history.diagnostics(request.app.state.engine, run_id))


@router.get("/tasks/{task_id}/versions/{version}/impact")
def impact(request: Request, task_id: str, version: str, against: str | None = None):
    return ok(inspectors.impact(request.app.state.engine, task_id, version, against))
