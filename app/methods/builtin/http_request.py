"""Built-in Method: core.http_request (v1.0.0)."""
from __future__ import annotations

import time
from typing import Any

import httpx

from app.methods.base import (
    BaseMethod,
    MethodContext,
    MethodExecutionError,
    MethodTimeoutError,
)


class HttpRequestMethod(BaseMethod):
    method_id = "core.http_request"
    version = "1.0.0"
    name = "HTTP Request"
    description = "Perform an outbound HTTP request via HTTPX. Non-2xx status codes are returned as output; transport failures raise execution_error."
    input_schema = {
        "type": "object",
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "pattern": "^https?://.+"},
            "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]},
            "headers": {"type": "object"},
            "params": {"type": "object"},
            "body": {},
            "timeout_seconds": {"type": "number", "minimum": 0.1, "maximum": 3600},
            "idempotency_key": {"type": "string"},
        },
    }
    output_schema = {
        "type": "object",
        "required": ["status_code", "headers", "body", "elapsed_ms"],
        "properties": {
            "status_code": {"type": "integer"},
            "headers": {"type": "object"},
            "body": {},
            "elapsed_ms": {"type": "number"},
            "url": {"type": "string"},
        },
    }
    timeout = 30.0
    retry_policy = {"max_attempts": 1, "delay_seconds": 0}
    idempotency = "execution_id"
    side_effect = True

    def __init__(self, default_timeout: float = 30.0) -> None:
        self.timeout = float(default_timeout)

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        url = inputs["url"]
        method = str(inputs.get("method") or "GET").upper()
        headers = dict(inputs.get("headers") or {})
        params = inputs.get("params")
        timeout = float(inputs.get("timeout_seconds") or self.timeout or 30.0)
        idem_key = inputs.get("idempotency_key") or context.idempotency_key
        if idem_key and not any(k.lower() == "idempotency-key" for k in headers):
            headers["Idempotency-Key"] = str(idem_key)
        kwargs: dict[str, Any] = {"headers": headers, "params": params, "timeout": timeout}
        body = inputs.get("body")
        if body is not None:
            if isinstance(body, (dict, list, int, float, bool)):
                kwargs["json"] = body
            else:
                kwargs["content"] = str(body)
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(follow_redirects=True) as client:
                resp = await client.request(method, url, **kwargs)
        except httpx.TimeoutException as exc:
            raise MethodTimeoutError(f"HTTP request to {url} timed out after {timeout}s") from exc
        except httpx.HTTPError as exc:
            raise MethodExecutionError("HTTP_REQUEST_FAILED", f"HTTP request to {url} failed: {exc}", details=[{"url": url}]) from exc
        elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        ctype = resp.headers.get("content-type", "")
        parsed: Any
        if "json" in ctype.lower():
            try:
                parsed = resp.json()
            except ValueError:
                parsed = resp.text
        else:
            parsed = resp.text
        return {
            "status_code": resp.status_code,
            "headers": {k.lower(): v for k, v in resp.headers.items()},
            "body": parsed,
            "elapsed_ms": elapsed_ms,
            "url": str(resp.url),
        }
