"""Webhook endpoint: triggers Runs through enabled Routes and returns HTTP responses."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

from fastapi import APIRouter, Request
from starlette.responses import Response

from app.http_modes import deliver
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

    if "last-event-id" in request.headers or "x-duracron-resume-token" in request.headers:
        return Response("Invalid initiation headers",400)
    body_data: Any = {}
    if raw_body and raw_body.strip():
        try:
            body_data = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise EngineError(INVALID_REQUEST, "Request body must be valid JSON", details=[{"error": str(exc)}])
    query = {k: v for k, v in request.query_params.items()}
    grouped = {}
    for key, value in request.scope["headers"]:
        grouped.setdefault(key.decode("latin-1").lower(), []).append(value.decode("latin-1"))
    headers = {key: ", ".join(values) for key, values in grouped.items()}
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
            if idem.get("response_body_mode") in ("stream","sse"):
                return Response("STREAM_USE_RESUME" if idem["response_body_mode"]=="sse" else "STREAM_NOT_REPLAYABLE",409)
            return await asyncio.to_thread(deliver, request, {
                "status_code": idem["response_status_code"], "headers": idem.get("response_headers") or {},
                "body": idem.get("response_body"), "body_mode": idem.get("response_body_mode", "json"),
                "meta": idem.get("response_meta")})
    run = result.get("run")
    if not run:
        raise EngineError(INVALID_REQUEST, "Failed to create run for webhook")
    run_id = run["run_id"]

    timeout_seconds = float(config.get("response_timeout_seconds") or engine.settings.response_timeout_seconds)
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while True:
        resp = await asyncio.to_thread(engine.backend.get_response, run_id)
        if resp is not None:
            if resp.get("body_mode") in ("stream","sse"):
                return await engine.backend.streams.attach(engine,resp["meta"]["stream_id"])
            return await asyncio.to_thread(deliver, request, resp)
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(min(0.05, max(0.01, deadline - time.monotonic())))

    # Response timeout: commit the default timeout response (idempotently) and return whatever is committed.
    default_responses = config.get("default_responses") or {}
    timeout_override = default_responses.get("timeout")
    if timeout_override:
        await asyncio.to_thread(engine.backend.commit_custom_default_response, run_id, "default_timeout", timeout_override)
    if not timeout_override or not await asyncio.to_thread(engine.backend.get_response,run_id):
        await asyncio.to_thread(engine.backend.commit_default_timeout_response, run_id)
    resp = await asyncio.to_thread(engine.backend.get_response, run_id)
    if resp and resp.get("body_mode") in ("stream","sse"):
        return await engine.backend.streams.attach(engine,resp["meta"]["stream_id"])
    if resp is None:  # pragma: no cover - defensive
        raise EngineError(INVALID_REQUEST, "Unable to commit default timeout response")
    return await asyncio.to_thread(deliver, request, resp)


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


@router.get("/webhook-streams/{stream_id}")
async def resume_stream(stream_id: str, request: Request):
    import secrets
    from app.streams import digest
    engine = request.app.state.engine
    if len(request.headers.getlist("x-duracron-resume-token")) > 1:
        return Response(status_code=400)
    token = request.headers.get("x-duracron-resume-token", "")
    if not token or not token.isascii() or len(token) > 128:
        return Response(status_code=404)
    row = await asyncio.to_thread(engine.backend.streams.metadata, stream_id)
    if not token or not row or not secrets.compare_digest(row["resume_token_hash"] or "",digest(token)):
        return Response(status_code=404)
    route = await asyncio.to_thread(engine.route_service.get_route,row["route_id"])
    if not route["enabled"]:
        return Response(status_code=404)
    cfg = route["config"]
    if not ip_allowed(cfg.get("ip_allowlist"),request.client.host if request.client else None):
        return Response(status_code=403)
    if not evaluate_auth(cfg.get("auth"),dict(request.headers),b"",engine.secret_service):
        return Response(status_code=401)
    limit = (cfg.get("rate_limit") or {}).get("requests_per_minute",engine.settings.route_rate_limit_per_minute)
    if not engine.rate_limit.check_and_consume(route["route_id"],limit,engine.clock())[0]:
        return Response(status_code=429)
    ids = request.headers.getlist("last-event-id")
    cursor = ids[0] if ids else "0"
    if len(ids)>1 or not cursor.isascii() or not cursor.isdigit() or len(cursor)>19 or int(cursor)>2**63-1:
        return Response("STREAM_CURSOR_INVALID",400)
    if int(cursor)>row["last_seq"]:
        return Response("STREAM_CURSOR_AHEAD",409)
    return await engine.backend.streams.attach(engine,stream_id,token,int(cursor))
