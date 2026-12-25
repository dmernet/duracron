"""HTTP middleware for the management API v1 conventions (document 05 section 4).

- Validates ``X-API-Version`` (any value other than ``1`` -> 400 API_VERSION_UNSUPPORTED).
- Validates ``X-Actor-Id`` / ``X-Request-Id`` header syntax.
- Records ``request.state.actor`` and ``request.state.request_id`` for audit use.
- Echoes or generates ``X-Request-Id`` on every management response.
- Adds ``Deprecation`` / ``Link`` headers to legacy (unprefixed) management paths.
"""
from __future__ import annotations

import re
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.errors import API_VERSION_UNSUPPORTED, INVALID_REQUEST, EngineError
from app.api.common import error_response

_HEADER_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,128}$")

# core management prefixes that have legacy (unprefixed) aliases.
_LEGACY_PREFIXES = ("/tasks", "/runs", "/methods", "/plugins", "/routes", "/schedules")

# Unversioned surfaces (never get deprecation headers, never under /api/v1).
_UNVERSIONED_PREFIXES = (
    "/webhook-streams", "/assets", "/webhooks", "/healthz", "/readyz", "/metrics", "/openapi.json", "/docs",
    "/redoc", "/debug",
)


def is_legacy_management_path(path: str) -> bool:
    if path.startswith("/api/"):
        return False
    for p in _UNVERSIONED_PREFIXES:
        if path == p or path.startswith(p + "/"):
            return False
    for p in _LEGACY_PREFIXES:
        if path == p or path.startswith(p + "/"):
            return True
    return False


class ManagementMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # 1) X-API-Version
        api_version = request.headers.get("x-api-version")
        if api_version is not None and api_version.strip() != "1":
            return error_response(
                API_VERSION_UNSUPPORTED,
                f"Unsupported API version '{api_version}'",
                details=[{"header": "X-API-Version", "supported": "1"}],
                status_code=400,
            )

        # 2) actor / request id headers
        actor = request.headers.get("x-actor-id")
        if actor is not None and not _HEADER_RE.match(actor):
            return error_response(
                INVALID_REQUEST, "X-Actor-Id header format is invalid",
                details=[{"header": "X-Actor-Id"}], status_code=400,
            )
        request_id = request.headers.get("x-request-id")
        if request_id is not None and not _HEADER_RE.match(request_id):
            return error_response(
                INVALID_REQUEST, "X-Request-Id header format is invalid",
                details=[{"header": "X-Request-Id"}], status_code=400,
            )
        if request_id is None or request_id == "":
            request_id = uuid.uuid4().hex
        request.state.actor = actor or "anonymous"
        request.state.request_id = request_id

        response: Response = await call_next(request)

        # 3) correlation + deprecation headers on the response
        response.headers["X-Request-Id"] = request_id
        if is_legacy_management_path(request.url.path):
            response.headers["Deprecation"] = "true"
            response.headers["Link"] = f'</api/v1{request.url.path}>; rel="successor-version"'
        return response


def get_actor(request: Request) -> str:
    return getattr(request.state, "actor", "anonymous")


def get_request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or uuid.uuid4().hex
