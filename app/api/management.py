"""Management API routes (admin-token protected)."""
from __future__ import annotations

import asyncio
from typing import Any, Optional

from fastapi import APIRouter, Depends, Request, UploadFile, File

from app.api.common import (
    enforce_if_match,
    ok,
    parse_if_match,
    parse_pagination,
    read_json_body,
    read_json_object,
    require_admin,
)
from app.api.common import optional_bool
from app.api.middleware import get_actor, get_request_id
from app.core.errors import (
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    METHOD_VERSION_NOT_FOUND,
    TASK_VALIDATION_ERROR,
    VERSION_REQUIRED,
    EngineError,
)
from app.core.logging import get_logger

logger = get_logger("api")

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    return await asyncio.to_thread(fn, *args, **kwargs)


# ======================================================================
# Tasks
# ======================================================================
@router.post("/tasks", tags=["tasks"])
async def create_task(request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_body(request, error_code=TASK_VALIDATION_ERROR)
    data = await _call(engine.task_service.create_task, body,
                       actor=get_actor(request), request_id=get_request_id(request))
    return ok(data, 201)


@router.get("/tasks", tags=["tasks"])
async def list_tasks(request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    data = await _call(engine.task_service.list_tasks, page=page, page_size=page_size)
    return ok(data)


@router.post("/tasks/validate", tags=["tasks"])
async def validate_task(request: Request) -> Any:
    engine = _engine(request)
    raw = await read_json_body(request, error_code=TASK_VALIDATION_ERROR)
    mode = request.query_params.get("mode")
    if isinstance(raw, dict) and "task_id" not in raw and ("definition" in raw or "task" in raw):
        body_mode = raw.get("mode")
        if body_mode:
            mode = body_mode
        raw = raw.get("definition", raw.get("task"))
    data = await _call(engine.task_service.validate, raw, mode or "draft")
    return ok(data)


@router.post("/tasks/import", tags=["tasks"])
async def import_task(request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_body(request, error_code=TASK_VALIDATION_ERROR)
    data = await _call(engine.task_service.create_task, body)
    return ok(data, 201)


@router.get("/tasks/{task_id}", tags=["tasks"])
async def get_task(task_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.task_service.get_task, task_id))


@router.get("/tasks/{task_id}/versions/{version}", tags=["tasks"])
async def get_task_version(task_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.task_service.get_task_version, task_id, version))


@router.put("/tasks/{task_id}/versions/{version}", tags=["tasks"])
async def update_task_draft(task_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_body(request, error_code=TASK_VALIDATION_ERROR)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.task_service.update_draft, task_id, version, body,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.delete("/tasks/{task_id}/versions/{version}", tags=["tasks"])
async def delete_task_draft(task_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    return ok(await _call(engine.task_service.delete_draft, task_id, version,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.post("/tasks/{task_id}/versions/{version}/publish", tags=["tasks"])
async def publish_task(task_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.task_service.publish, task_id, version,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.post("/tasks/{task_id}/versions/{version}/deprecate", tags=["tasks"])
async def deprecate_task(task_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.task_service.deprecate, task_id, version,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.get("/tasks/{task_id}/versions/{version}/export", tags=["tasks"])
async def export_task(task_id: str, version: str, request: Request, include_functions: bool = False) -> Any:
    engine = _engine(request)
    if include_functions:
        return ok(await _call(engine.task_service.export_with_functions, task_id, version))
    return ok(await _call(engine.task_service.export_definition, task_id, version))


@router.post("/tasks/{task_id}/versions/{version}/run", tags=["tasks"])
async def run_task(task_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    mode = request.query_params.get("mode", "published")
    if mode not in ("published", "draft"):
        raise EngineError(INVALID_REQUEST, "Query parameter 'mode' must be 'published' or 'draft'",
                          details=[{"field": "mode", "value": mode}])
    if mode == "draft":
        body = await read_json_object(request, allow_empty=True, error_code=INVALID_REQUEST)
        allowed = {"input", "allow_side_effects"}
        unknown = sorted(set(body.keys()) - allowed)
        if unknown:
            raise EngineError(INVALID_REQUEST, f"Unknown draft-run field(s): {', '.join(unknown)}",
                              details=[{"field": k} for k in unknown])
        input_data = body.get("input", {})
        if input_data is None:
            input_data = {}
        if not isinstance(input_data, dict):
            raise EngineError(INVALID_REQUEST, "input must be an object", details=[{"field": "input"}])
        allow = optional_bool(body, "allow_side_effects")
        from app.run_ops import create_test_run
        result = await _call(create_test_run, engine, task_id, version, input_data, allow,
                             actor=get_actor(request), request_id=get_request_id(request))
        data: dict[str, Any] = {"run": result.get("run"), "duplicate": False, "idempotency": None}
        return ok(data, 201)
    body = await read_json_object(request, allow_empty=True, error_code=INVALID_REQUEST)
    if "input" in body:
        input_data = body.get("input")
        if input_data is None:
            input_data = {}
    else:
        input_data = body
    idem_key = request.headers.get("idempotency-key")
    if idem_key is not None:
        idem_key = idem_key.strip()
        if not idem_key:
            idem_key = None
        elif len(idem_key) > 255:
            raise EngineError(INVALID_REQUEST, "Idempotency-Key must be at most 255 characters",
                              details=[{"header": "Idempotency-Key"}])
    result = await _call(
        engine.run_service.create_run_from_task,
        task_id, version, input_data,
        trigger_source="api",
        idempotency_scope="api" if idem_key else None,
        idempotency_key=idem_key,
        triggered_by=get_actor(request), audit=(get_actor(request), get_request_id(request), "TASK_RUN"),
    )
    duplicate = bool(result.get("duplicate"))
    data: dict[str, Any] = {"run": result.get("run"), "duplicate": duplicate}
    if duplicate and result.get("idempotency"):
        idem = result["idempotency"]
        data["idempotency"] = {
            "scope": idem.get("scope"), "key": idem.get("key"), "run_id": idem.get("run_id"),
        }
    return ok(data, 200 if duplicate else 201)


# ======================================================================
# Runs
# ======================================================================
@router.get("/runs", tags=["runs"])
async def list_runs(request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    filters = {}
    for key in ("status", "task_id", "task_version", "parent_run_id", "trigger_source", "run_id", "run_kind"):
        val = request.query_params.get(key)
        if val:
            filters[key] = val
    if request.url.path.startswith("/api/v1/"):
        if request.query_params.get("run_kind", "production") not in ("production", "test", "all"):
            raise EngineError(INVALID_REQUEST, "Invalid run_kind")
    else:
        filters.setdefault("run_kind", "all")
    data = await _call(engine.run_service.list_runs, page=page, page_size=page_size, filters=filters)
    return ok(data)


@router.get("/runs/{run_id}", tags=["runs"])
async def get_run(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.run_service.get_run, run_id))


@router.get("/runs/{run_id}/nodes", tags=["runs"])
async def list_run_nodes(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    return ok(await _call(engine.run_service.list_run_nodes, run_id, page=page, page_size=page_size))


@router.post("/runs/{run_id}/cancel", tags=["runs"])
async def cancel_run(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.run_service.cancel_run, run_id, audit=(get_actor(request), get_request_id(request))))


@router.post("/runs/{run_id}/resume", tags=["runs"])
async def resume_run(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_object(request, allow_empty=True, error_code=INVALID_REQUEST)
    confirm = optional_bool(body, "confirm_side_effect", "allow_side_effect_retry")
    return ok(await _call(engine.run_service.resume_run, run_id, confirm_side_effect=confirm,
                          audit=(get_actor(request), get_request_id(request))))


# ======================================================================
# Methods
# ======================================================================
@router.get("/methods", tags=["methods"])
async def list_methods(request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    filters: dict[str, Any] = {}
    for key in ("method_id", "plugin_id", "provider_type", "status", "version"):
        val = request.query_params.get(key)
        if val:
            filters[key] = val
    total, rows = await _call(engine.registry.list_methods, page=page, page_size=page_size, filters=filters)
    from app.methods.registry import public_method_dict
    return ok({"total": total, "page": page, "page_size": page_size,
               "items": [public_method_dict(r) for r in rows]})


@router.get("/methods/{method_id}", tags=["methods"])
async def get_method(method_id: str, request: Request) -> Any:
    engine = _engine(request)
    versions = await _call(engine.registry.list_versions, method_id)
    if versions is None:
        raise EngineError(METHOD_NOT_FOUND, f"Method not found: {method_id}",
                          details=[{"method_id": method_id}])
    from app.methods.registry import public_method_dict
    return ok({"method_id": method_id, "versions": [public_method_dict(v) for v in versions]})


@router.get("/methods/{method_id}/versions", tags=["methods"])
async def list_method_versions(method_id: str, request: Request) -> Any:
    engine = _engine(request)
    versions = await _call(engine.registry.list_versions, method_id)
    if versions is None:
        raise EngineError(METHOD_NOT_FOUND, f"Method not found: {method_id}",
                          details=[{"method_id": method_id}])
    from app.methods.registry import public_method_dict
    return ok({"method_id": method_id, "versions": [public_method_dict(v) for v in versions]})


@router.get("/methods/{method_id}/versions/{version}", tags=["methods"])
async def get_method_version(method_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    row = await _call(engine.registry.get_method_row, method_id, version)
    if row is None:
        if await _call(engine.registry.has_method_id, method_id):
            raise EngineError(METHOD_VERSION_NOT_FOUND, f"Method version not found: {method_id}@{version}",
                              details=[{"method_id": method_id, "version": version}])
        raise EngineError(METHOD_NOT_FOUND, f"Method not found: {method_id}",
                          details=[{"method_id": method_id}])
    from app.methods.registry import public_method_dict
    return ok(public_method_dict(row))


# ======================================================================
# Plugins
# ======================================================================
@router.post("/plugins/upload", tags=["plugins"])
async def upload_plugin(request: Request, file: UploadFile = File(...)) -> Any:
    engine = _engine(request)
    content = await file.read()
    data = await _call(engine.plugin_manager.upload_plugin, content, file.filename or "",
                       actor=get_actor(request), request_id=get_request_id(request))
    return ok(data, 201)


@router.get("/plugins", tags=["plugins"])
async def list_plugins(request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    data = await _call(
        engine.plugin_manager.list_plugins,
        page=page, page_size=page_size,
        status=request.query_params.get("status"),
        plugin_id=request.query_params.get("plugin_id"),
    )
    return ok(data)


@router.get("/plugins/{plugin_id}", tags=["plugins"])
async def get_plugin(plugin_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.plugin_manager.get_plugin, plugin_id))


@router.get("/plugins/{plugin_id}/versions/{version}", tags=["plugins"])
async def get_plugin_version(plugin_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.plugin_manager.get_plugin_version, plugin_id, version))


@router.post("/plugins/{plugin_id}/versions/{version}/enable", tags=["plugins"])
async def enable_plugin(plugin_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.plugin_manager.enable_plugin, plugin_id, version,
                          actor=get_actor(request), request_id=get_request_id(request)))


@router.post("/plugins/{plugin_id}/versions/{version}/disable", tags=["plugins"])
async def disable_plugin(plugin_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.plugin_manager.disable_plugin, plugin_id, version,
                          actor=get_actor(request), request_id=get_request_id(request)))


@router.post("/plugins/{plugin_id}/versions/{version}/uninstall", tags=["plugins"])
async def uninstall_plugin(plugin_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.plugin_manager.uninstall_plugin, plugin_id, version,
                          actor=get_actor(request), request_id=get_request_id(request)))


@router.delete("/plugins/{plugin_id}/versions/{version}", tags=["plugins"])
async def delete_plugin_version(plugin_id: str, version: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.plugin_manager.delete_plugin_version, plugin_id, version,
                          actor=get_actor(request), request_id=get_request_id(request)))


async def _require_version_param(request: Request) -> str:
    version = request.query_params.get("version")
    if not version:
        body = await read_json_object(request, allow_empty=True, error_code=INVALID_REQUEST)
        version = body.get("version")
    if not isinstance(version, str) or not version.strip():
        raise EngineError(
            VERSION_REQUIRED,
            "version is required (query parameter 'version' or body field 'version')",
            http_status=400, details=[{"field": "version"}],
        )
    return version.strip()


@router.post("/plugins/{plugin_id}/enable", tags=["plugins"])
async def enable_plugin_shorthand(plugin_id: str, request: Request) -> Any:
    engine = _engine(request)
    version = await _require_version_param(request)
    return ok(await _call(engine.plugin_manager.enable_plugin, plugin_id, version,
                          actor=get_actor(request), request_id=get_request_id(request)))


@router.post("/plugins/{plugin_id}/disable", tags=["plugins"])
async def disable_plugin_shorthand(plugin_id: str, request: Request) -> Any:
    engine = _engine(request)
    version = await _require_version_param(request)
    return ok(await _call(engine.plugin_manager.disable_plugin, plugin_id, version,
                          actor=get_actor(request), request_id=get_request_id(request)))


@router.post("/plugins/{plugin_id}/uninstall", tags=["plugins"])
async def uninstall_plugin_shorthand(plugin_id: str, request: Request) -> Any:
    engine = _engine(request)
    version = await _require_version_param(request)
    return ok(await _call(engine.plugin_manager.uninstall_plugin, plugin_id, version,
                          actor=get_actor(request), request_id=get_request_id(request)))


@router.delete("/plugins/{plugin_id}", tags=["plugins"])
async def delete_plugin_shorthand(plugin_id: str, request: Request) -> Any:
    engine = _engine(request)
    version = await _require_version_param(request)
    return ok(await _call(engine.plugin_manager.delete_plugin_version, plugin_id, version,
                          actor=get_actor(request), request_id=get_request_id(request)))


# ======================================================================
# Routes
# ======================================================================
@router.post("/routes", tags=["routes"])
async def create_route(request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_body(request)
    return ok(await _call(engine.route_service.create_route, body,
                          actor=get_actor(request), request_id=get_request_id(request)), 201)


@router.get("/routes", tags=["routes"])
async def list_routes(request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    filters = {}
    if request.query_params.get("task_id"):
        filters["task_id"] = request.query_params.get("task_id")
    if request.query_params.get("enabled") is not None:
        filters["enabled"] = request.query_params.get("enabled")
    return ok(await _call(engine.route_service.list_routes, page=page, page_size=page_size, filters=filters))


@router.get("/routes/{route_id}", tags=["routes"])
async def get_route(route_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.route_service.get_route, route_id))


@router.put("/routes/{route_id}", tags=["routes"])
async def update_route(route_id: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_body(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.route_service.update_route, route_id, body,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.post("/routes/{route_id}/enable", tags=["routes"])
async def enable_route(route_id: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.route_service.set_enabled, route_id, True,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.post("/routes/{route_id}/disable", tags=["routes"])
async def disable_route(route_id: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.route_service.set_enabled, route_id, False,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.delete("/routes/{route_id}", tags=["routes"])
async def delete_route(route_id: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    return ok(await _call(engine.route_service.delete_route, route_id,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


# ======================================================================
# Schedules
# ======================================================================
@router.post("/schedules", tags=["schedules"])
async def create_schedule(request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_body(request)
    return ok(await _call(engine.schedule_service.create_schedule, body,
                          actor=get_actor(request), request_id=get_request_id(request)), 201)


@router.get("/schedules", tags=["schedules"])
async def list_schedules(request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    filters = {}
    if request.query_params.get("task_id"):
        filters["task_id"] = request.query_params.get("task_id")
    if request.query_params.get("enabled") is not None:
        filters["enabled"] = request.query_params.get("enabled")
    return ok(await _call(engine.schedule_service.list_schedules, page=page, page_size=page_size, filters=filters))


@router.get("/schedules/{schedule_id}", tags=["schedules"])
async def get_schedule(schedule_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.schedule_service.get_schedule, schedule_id))


@router.put("/schedules/{schedule_id}", tags=["schedules"])
async def update_schedule(schedule_id: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_body(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.schedule_service.update_schedule, schedule_id, body,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.post("/schedules/{schedule_id}/enable", tags=["schedules"])
async def enable_schedule(schedule_id: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.schedule_service.set_enabled, schedule_id, True,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.post("/schedules/{schedule_id}/disable", tags=["schedules"])
async def disable_schedule(schedule_id: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    enforce_if_match(request, engine.settings, if_match)
    return ok(await _call(engine.schedule_service.set_enabled, schedule_id, False,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))


@router.delete("/schedules/{schedule_id}", tags=["schedules"])
async def delete_schedule(schedule_id: str, request: Request) -> Any:
    engine = _engine(request)
    if_match = parse_if_match(request)
    return ok(await _call(engine.schedule_service.delete_schedule, schedule_id,
                          actor=get_actor(request), request_id=get_request_id(request),
                          if_match=if_match))
