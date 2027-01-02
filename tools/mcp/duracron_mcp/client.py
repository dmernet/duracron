"""HTTP client for the DuraCron management API (standard library only)."""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

# Keys whose values are always scrubbed before anything reaches a client
# transcript. DuraCron secrets are write-only, but defensive scrubbing keeps a
# misbehaving proxy or echo from leaking credentials.
SENSITIVE_KEYS = {
    "authorization",
    "token",
    "admin_token",
    "access_token",
    "api_key",
    "apikey",
    "password",
    "secret_value",
    "x-admin-token",
}

HINTS = {
    400: "The request shape was rejected. Check the tool arguments against the OpenAPI schema.",
    401: "Authentication failed. Configure the engine admin token (DURACRON_ADMIN_TOKEN) on the MCP server.",
    403: "The token is valid but not allowed to perform this operation.",
    404: "The resource was not found. Refresh IDs with list_tasks / list_runs / list_routes.",
    405: "The method is not allowed for this resource.",
    409: "Conflict: the resource already exists, changed concurrently (If-Match), or conflicts with a dependency.",
    422: "The engine rejected the definition. Read the details array and fix the reported fields before retrying.",
    429: "The engine is rate limiting requests. Retry after a short pause.",
}


class ApiError(Exception):
    """Normalized engine error safe to hand back to an MCP client."""

    def __init__(
        self,
        code: str,
        message: str,
        details: Any = None,
        http_status: int | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details if details is not None else []
        self.http_status = http_status
        self.hint = hint

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        if self.http_status is not None:
            out["http_status"] = self.http_status
        if self.hint:
            out["hint"] = self.hint
        return out


def redact(value: Any) -> Any:
    """Recursively drop sensitive keys from a JSON-like structure."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if str(key).lower() in SENSITIVE_KEYS:
                out[key] = "[redacted]"
            else:
                out[key] = redact(item)
        return out
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


class EngineClient:
    """Small JSON client around ``/api/v1`` with normalized errors."""

    def __init__(self, base_url: str, token: str = "", timeout: float = 30.0) -> None:
        self.base_url = (base_url or "http://127.0.0.1:8000").rstrip("/")
        self.token = token or ""
        self.timeout = timeout

    # -- low level ---------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Any:
        url = self.base_url + path
        if query:
            params = {k: v for k, v in query.items() if v is not None and v != ""}
            if params:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)

        request_headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        else:
            data = None
        if self.token:
            request_headers["Authorization"] = "Bearer " + self.token
        for key, value in (headers or {}).items():
            if value is not None and value != "":
                request_headers[key] = str(value)

        req = urllib.request.Request(url, data=data, headers=request_headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read()
                return self._unwrap(resp.status, raw)
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except OSError:
                pass
            self._raise_http(exc.code, raw)
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ApiError(
                "ENGINE_UNREACHABLE",
                f"Cannot reach the DuraCron engine at {self.base_url}: {reason}",
                http_status=None,
                hint="Check the engine URL (DURACRON_API_URL) and that the engine is running.",
            ) from None
        except OSError as exc:
            raise ApiError(
                "ENGINE_UNREACHABLE",
                f"Network error talking to {self.base_url}: {exc}",
                hint="Check the engine URL (DURACRON_API_URL) and that the engine is running.",
            ) from None
        raise ApiError("INTERNAL_ERROR", "Unreachable")  # pragma: no cover

    @staticmethod
    def _unwrap(status: int, raw: bytes) -> Any:
        if not raw:
            return {}
        text = raw.decode("utf-8", errors="replace")
        try:
            payload = json.loads(text)
        except ValueError:
            if status >= 400:
                raise ApiError(f"HTTP_{status}", text[:500] or f"HTTP {status}", http_status=status)
            return text
        if isinstance(payload, dict) and isinstance(payload.get("success"), bool):
            if payload.get("success") is False:
                err = payload.get("error") or {}
                raise ApiError(
                    str(err.get("code") or "ENGINE_ERROR"),
                    str(err.get("message") or "Engine request failed"),
                    details=err.get("details") or [],
                    http_status=status,
                )
            return payload.get("data")
        if status >= 400:
            raise ApiError(f"HTTP_{status}", str(payload)[:500], http_status=status)
        return payload

    @staticmethod
    def _raise_http(status: int, raw: bytes) -> None:
        text = raw.decode("utf-8", errors="replace") if raw else ""
        payload: Any = None
        try:
            payload = json.loads(text) if text else None
        except ValueError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("success"), bool):
            err = payload.get("error") or {}
            raise ApiError(
                str(err.get("code") or f"HTTP_{status}"),
                str(err.get("message") or f"Engine returned HTTP {status}"),
                details=err.get("details") or [],
                http_status=status,
                hint=HINTS.get(status),
            )
        if isinstance(payload, dict) and isinstance(payload.get("detail"), str):
            message = payload["detail"]
        elif isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            message = str(payload["error"].get("message") or f"HTTP {status}")
        else:
            message = (text or f"Engine returned HTTP {status}")[:500]
        raise ApiError(f"HTTP_{status}", message, http_status=status, hint=HINTS.get(status))
