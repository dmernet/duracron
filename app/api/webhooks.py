"""Webhook endpoint: triggers Runs through enabled Routes and returns HTTP responses."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

from fastapi import APIRouter, Request
from starlette.responses import Response

from app.core.errors import (
    INVALID_REQUEST,
    ROUTE_RATE_LIMITED,
    WEBHOOK_AUTH_FAILED,
    WEBHOOK_IP_FORBIDDEN,
    EngineError,
)
from app.core.logging import get_logger
from app.core.utils import json_dumps, sha256_hex
from app.webhook_security import evaluate_auth, ip_allowed

logger = get_logger("webhook")

router = APIRouter()

_WEBHOOK_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


def raw_http_response(status_code: int, headers: Optional[dict], body: Any) -> Response:
    out_headers: dict[str, str] = {}
    if isinstance(headers, dict):
        for k, v in headers.items():
            lk = str(k).lower()
            if lk in ("content-length", "transfer-encoding", "connection"):
                continue
            out_headers[str(k)] = str(v)
    if not any(k.lower() == "content-type" for k in out_headers):
        out_headers["Content-Type"] = "application/json"
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    return Response(content=payload, status_code=int(status_code), headers=out_headers)


async def webhook(route_path: str, request: Request) -> Response:  # pragma: no cover - thin alias
    engine = request.app.state.engine
    method = request.method.upper()
    route = await asyncio.to_thread(engine.route_service.match_route, method, route_path)
    config = route.get("config") or {}

    # 1) IP allowlist
    peer = request.client.host if request.client is not None else None
    if not ip_allowed(config.get("ip_allowlist"), peer):
        raise EngineError(WEBHOOK_IP_FORBIDDEN, "Webhook peer address is not allowed",
                          details=[{"route_id": route["route_id"]}])

    # 2) authentication
    raw_body = await request.body()
    headers_lower = {k.lower(): v for k, v in request.headers.items()}
    if not evaluate_auth(config.get("auth"), headers_lower, raw_body, engine.secret_service):
        raise EngineError(WEBHOOK_AUTH_FAILED, "Webhook authentication failed",
                          details=[{"route_id": route["route_id"]}])

    # 3) rate limit
    policy = config.get("rate_limit")
    limit = engine.settings.route_rate_limit_per_minute if policy is None else policy["requests_per_minute"]
    allowed, retry_after = engine.rate_limit.check_and_consume(route["route_id"], limit, engine.clock())
    if not allowed:
        from app.api.common import error_response
        resp = error_response(ROUTE_RATE_LIMITED, "Route rate limit exceeded", details=[], status_code=429)
        resp.headers["Retry-After"] = str(retry_after)
        return resp

    body_data: Any = {}
    if raw_body and raw_body.strip():
        try:
            body_data = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise EngineError(INVALID_REQUEST, "Request body must be valid JSON", details=[{"error": str(exc)}])
    query = {k: v for k, v in request.query_params.items()}
    headers = {k.lower(): v for k, v in request.headers.items()}
    path_params = {"route_path": route_path}
    full_path = request.url.path
    request_ctx = {
        "body": body_data if body_data is not None else {},
        "query": query,
        "headers": headers,
        "path_params": path_params,
        "method": method,
        "path": full_path,
        "route": {"route_id": route["route_id"]},
    }
    input_data = await asyncio.to_thread(engine.route_service.build_webhook_input, route, request_ctx)

    idem_key = request.headers.get("idempotency-key")
    if idem_key is not None:
        idem_key = idem_key.strip()
        if not idem_key:
            idem_key = None
        elif len(idem_key) > 255:
            raise EngineError(INVALID_REQUEST, "Idempotency-Key must be at most 255 characters",
                              details=[{"header": "Idempotency-Key"}])
    request_hash = sha256_hex(json_dumps({
        "route_id": route["route_id"],
        "method": method,
        "path": full_path,
        "route_path": route_path,
        "query": query,
        "body": body_data,
    }))
    result = await asyncio.to_thread(
        engine.run_service.create_run_from_task,
        route["task_id"], route["task_version"], input_data,
        trigger_source="webhook",
        trigger_ref=route["route_id"],
        idempotency_scope="webhook" if idem_key else None,
        idempotency_key=idem_key,
        request_hash=request_hash,
        triggered_by=f"webhook:{route['route_id']}",
    )
    if result.get("duplicate"):
        idem = result.get("idempotency") or {}
        if idem.get("response_status_code") is not None:
            return raw_http_response(
                int(idem["response_status_code"]),
                idem.get("response_headers"),
                idem.get("response_body"),
            )
    run = result.get("run")
    if not run:
        raise EngineError(INVALID_REQUEST, "Failed to create run for webhook")
    run_id = run["run_id"]

    timeout_seconds = float(config.get("response_timeout_seconds") or engine.settings.response_timeout_seconds)
    deadline = time.time() + max(0.0, timeout_seconds)
    while True:
        resp = await asyncio.to_thread(engine.backend.get_response, run_id)
        if resp is not None:
            return raw_http_response(resp["status_code"], resp.get("headers"), resp.get("body"))
        if time.time() >= deadline:
            break
        await asyncio.sleep(min(0.05, max(0.01, deadline - time.time())))

    # Response timeout: commit the default timeout response (idempotently) and return whatever is committed.
    default_responses = config.get("default_responses") or {}
    timeout_override = default_responses.get("timeout")
    if timeout_override:
        await asyncio.to_thread(engine.backend.commit_custom_default_response, run_id, "default_timeout", timeout_override)
    else:
        await asyncio.to_thread(engine.backend.commit_default_timeout_response, run_id)
    resp = await asyncio.to_thread(engine.backend.get_response, run_id)
    if resp is None:  # pragma: no cover - defensive
        raise EngineError(INVALID_REQUEST, "Unable to commit default timeout response")
    return raw_http_response(resp["status_code"], resp.get("headers"), resp.get("body"))


def _webhook_endpoint(http_method: str):
    """Create a distinctly named endpoint per HTTP method so OpenAPI operationIds stay unique."""

    async def endpoint(route_path: str, request: Request) -> Response:
        return await webhook(route_path, request)

    endpoint.__name__ = f"webhook_{http_method.lower()}"
    return endpoint


for _m in _WEBHOOK_METHODS:
    router.add_api_route(
        "/webhooks/{route_path:path}",
        _webhook_endpoint(_m),
        methods=[_m],
        tags=["webhooks"],
        name=f"webhook_{_m.lower()}",
        summary=f"Trigger a Routed Task via HTTP {_m}",
    )
