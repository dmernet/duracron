"""Shared API helpers: unified envelope, error handlers, pagination, auth."""
from __future__ import annotations

import json
import secrets
from typing import Any, Optional

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import (
    INVALID_REQUEST,
    INTERNAL_ERROR,
    METHOD_NOT_ALLOWED,
    NOT_FOUND,
    UNAUTHORIZED,
    EngineError,
)
from app.core.logging import get_logger

logger = get_logger("api")


def ok(data: Any = None, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"success": True, "data": data, "error": None})


def error_response(code: str, message: str, details: Optional[list] = None, status_code: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"success": False, "data": None, "error": {"code": code, "message": message, "details": details or []}},
    )


def engine_error_response(exc: EngineError) -> JSONResponse:
    return error_response(exc.code, exc.message, exc.details, status_code=exc.http_status or 500)


def register_exception_handlers(app: Any) -> None:
    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(EngineError)
    async def _handle_engine_error(request: Request, exc: EngineError) -> JSONResponse:
        return engine_error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = []
        for e in exc.errors():
            details.append({
                "loc": [str(x) for x in e.get("loc", [])],
                "msg": str(e.get("msg", "invalid value")),
                "type": str(e.get("type", "value_error")),
            })
        return error_response(INVALID_REQUEST, "Request parameter validation failed", details, status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exc(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            code = NOT_FOUND
            message = f"Resource not found: {request.url.path}"
        elif exc.status_code == 405:
            code = METHOD_NOT_ALLOWED
            message = f"Method {request.method} is not allowed for {request.url.path}"
        elif exc.status_code == 401:
            code = UNAUTHORIZED
            message = "Unauthorized"
        else:
            code = INVALID_REQUEST
            message = str(exc.detail) if exc.detail else "Request failed"
        resp = error_response(code, message, details=[], status_code=exc.status_code)
        if exc.headers:
            for k, v in exc.headers.items():
                if k.lower() != "content-type":
                    resp.headers[k] = v
        return resp

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled API error on %s %s", request.method, request.url.path)
        return error_response(INTERNAL_ERROR, "Internal server error", details=[{"error": type(exc).__name__}], status_code=500)


async def read_json_body(request: Request, *, allow_empty: bool = False, error_code: str = INVALID_REQUEST) -> Any:
    raw = await request.body()
    if raw is None or not raw.strip():
        if allow_empty:
            return {}
        raise EngineError(error_code, "Request body is required", details=[{"field": "body"}])
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise EngineError(error_code, "Request body must be valid JSON", details=[{"error": str(exc)}])


async def read_json_object(request: Request, *, allow_empty: bool = False, error_code: str = INVALID_REQUEST) -> dict:
    data = await read_json_body(request, allow_empty=allow_empty, error_code=error_code)
    if not isinstance(data, dict):
        raise EngineError(error_code, "Request body must be a JSON object", details=[{"actual_type": type(data).__name__}])
    return data


def parse_pagination(request: Request) -> tuple[int, int]:
    def _int(name: str, default: int, minimum: int, maximum: int) -> int:
        raw = request.query_params.get(name)
        if raw is None or raw == "":
            return default
        try:
            v = int(raw)
        except ValueError:
            raise EngineError(INVALID_REQUEST, f"Query parameter '{name}' must be an integer",
                              details=[{"field": name, "value": raw}])
        if v < minimum or v > maximum:
            raise EngineError(INVALID_REQUEST, f"Query parameter '{name}' must be between {minimum} and {maximum}",
                              details=[{"field": name, "value": raw, "min": minimum, "max": maximum}])
        return v

    page = _int("page", 1, 1, 10_000_000)
    page_size = _int("page_size", 20, 1, 500)
    return page, page_size


async def require_admin(request: Request) -> None:
    engine = request.app.state.engine
    token = engine.settings.admin_token
    if not token:
        return
    header = request.headers.get("authorization") or ""
    scheme, _, provided = header.partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(provided.strip(), token):
        raise EngineError(
            UNAUTHORIZED,
            "Missing or invalid admin token",
            details=[{"required_header": "Authorization: Bearer <ENGINE_ADMIN_TOKEN>"}],
        )


# ---------------------------------------------------------------------------
# Optimistic concurrency (document 05 section 4.4)
# ---------------------------------------------------------------------------
def parse_if_match(request: Request) -> Optional[int]:
    """Parse and validate an ``If-Match`` header; return the revision or None.

    The only accepted syntax is a double-quoted positive base-10 integer.
    """
    from app.core.errors import INVALID_REQUEST as _INVALID_REQUEST

    header = request.headers.get("if-match")
    if header is None:
        return None
    raw = header.strip()
    if not (len(raw) >= 3 and raw.startswith('"') and raw.endswith('"')):
        raise EngineError(
            _INVALID_REQUEST, "If-Match must be a double-quoted positive integer (e.g. \"3\")",
            details=[{"header": "If-Match"}],
        )
    inner = raw[1:-1]
    if not inner.isdigit() or int(inner) <= 0:
        raise EngineError(
            _INVALID_REQUEST, "If-Match must be a double-quoted positive integer (e.g. \"3\")",
            details=[{"header": "If-Match"}],
        )
    return int(inner)


def enforce_if_match(request: Request, settings: Any, if_match: Optional[int]) -> None:
    """Raise 428 when ENGINE_REQUIRE_IF_MATCH is set and If-Match is absent."""
    from app.core.errors import PRECONDITION_REQUIRED

    if getattr(settings, "require_if_match", False) and if_match is None:
        raise EngineError(
            PRECONDITION_REQUIRED,
            "If-Match header is required for revisioned resource mutations",
            details=[{"header": "If-Match"}],
        )


def check_revision(if_match: Optional[int], current_revision: int, *, resource_type: str,
                   resource_id: str) -> None:
    """Raise 409 REVISION_CONFLICT when If-Match does not match the current revision."""
    from app.core.errors import REVISION_CONFLICT

    if if_match is not None and if_match != current_revision:
        raise EngineError(
            REVISION_CONFLICT,
            "If-Match revision does not match the current resource revision",
            details={
                "resource_type": resource_type,
                "resource_id": resource_id,
                "expected_revision": if_match,
                "current_revision": current_revision,
            },
        )


# ---------------------------------------------------------------------------
# Cursor pagination (document 05 section 4.2)
# ---------------------------------------------------------------------------
def parse_cursor(request: Request, default_limit: int = 50, maximum_limit: int = 500) -> tuple[Optional[int], int]:
    def _int(name: str) -> Optional[int]:
        raw = request.query_params.get(name)
        if raw is None or raw == "":
            return None
        try:
            return int(raw)
        except ValueError:
            raise EngineError(INVALID_REQUEST, f"Query parameter '{name}' must be an integer",
                              details=[{"field": name, "value": raw}])

    after_id = _int("after_id")
    limit_raw = _int("limit")
    limit = default_limit if limit_raw is None else limit_raw
    if limit < 1 or limit > maximum_limit:
        raise EngineError(INVALID_REQUEST, f"Query parameter 'limit' must be between 1 and {maximum_limit}",
                          details=[{"field": "limit", "value": limit}])
    return after_id, limit


def optional_bool(body: dict, *names: str) -> bool:
    values = [body[name] for name in names if name in body]
    if any(type(v) is not bool for v in values) or len(set(values)) > 1:
        raise EngineError(INVALID_REQUEST, "Expected consistent boolean options",
                          details=[{"field": name} for name in names if name in body])
    return values[0] if values else False
