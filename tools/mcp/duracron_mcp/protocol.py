"""MCP JSON-RPC protocol handling shared by the stdio and HTTP transports."""
from __future__ import annotations

import json
from typing import Any

from . import SERVER_NAME, __version__
from .client import ApiError, EngineClient, redact
from .tools import (DEFAULT_PROFILE, PROFILE_DESCRIPTIONS, PROFILES, TOOLS,
                    InputError, Tool, call_tool)

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]
MAX_TEXT_CHARS = 120_000

INSTRUCTIONS = (
    "DuraCron is a headless workflow engine. Start with get_capabilities to read feature flags, "
    "node/trigger types and catalogs, then resolve exact method versions with get_method before "
    "putting them in a task. Author reliably: build the task definition, call validate_task with "
    "mode='publish', fix reported fields, create the draft with create_task, and publish_task "
    "only when the operator authorizes it. Create schedules/routes disabled (the default) and "
    "leave activation to an operator. After running or receiving a webhook, inspect the run with "
    "get_run and its steps with get_run_nodes: an HTTP response alone does not prove later work "
    "succeeded. Never copy secret values into task definitions; reference secrets by name."
)


class JsonRpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class McpServer:
    """Stateless MCP handler bound to one engine endpoint and one profile."""

    def __init__(self, base_url: str, token: str = "", profile: str = DEFAULT_PROFILE,
                 timeout: float = 30.0) -> None:
        if profile not in PROFILES:
            raise ValueError(
                f"Unknown permission profile {profile!r}; choose one of: {', '.join(PROFILES)}")
        self.base_url = base_url
        self.profile = profile
        self.scopes: frozenset[str] = PROFILES[profile]
        self.client = EngineClient(base_url, token, timeout=timeout)

    # -- catalog ------------------------------------------------------------
    def allowed_tools(self) -> list[Tool]:
        return [t for t in TOOLS.values() if t.scopes <= self.scopes]

    def info(self) -> dict:
        tools = []
        for tool in TOOLS.values():
            tools.append({
                "name": tool.name,
                "title": tool.title,
                "description": tool.description,
                "scopes": sorted(tool.scopes),
                "allowed": tool.scopes <= self.scopes,
                "readOnly": tool.read_only,
            })
        return {
            "server": SERVER_NAME,
            "version": __version__,
            "transport": "streamable-http",
            "endpoint": "/mcp",
            "profile": self.profile,
            "profiles": [
                {"name": name, "description": PROFILE_DESCRIPTIONS.get(name, ""),
                 "scopes": sorted(scopes), "current": name == self.profile}
                for name, scopes in PROFILES.items()
            ],
            "protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
            "tools": tools,
            "token_configured": bool(self.client.token),
        }

    # -- JSON-RPC -----------------------------------------------------------
    def handle_payload(self, payload: Any) -> Any:
        """Handle a single message or a batch. Returns response, list, or None."""
        if isinstance(payload, list):
            if not payload:
                return self._error(None, -32600, "Invalid Request: empty batch")
            responses = []
            for item in payload:
                resp = self.handle_message(item)
                if resp is not None:
                    responses.append(resp)
            return responses or None
        return self.handle_message(payload)

    def handle_message(self, message: Any) -> dict | None:
        if not isinstance(message, dict):
            return self._error(None, -32600, "Invalid Request")
        is_notification = "id" not in message
        msg_id = message.get("id")
        if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return None if is_notification else self._error(msg_id, -32600, "Invalid Request")
        method = message["method"]
        params = message.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return None if is_notification else self._error(msg_id, -32602, "Invalid params")

        try:
            result = self._dispatch(method, params)
        except JsonRpcError as exc:
            return None if is_notification else self._error(msg_id, exc.code, exc.message, exc.data)
        except Exception as exc:  # noqa: BLE001 - never crash the transport
            return None if is_notification else self._error(
                msg_id, -32603, f"Internal error: {type(exc).__name__}: {exc}")

        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id: Any, code: int, message: str, data: Any = None) -> dict:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        return {"jsonrpc": "2.0", "id": msg_id, "error": err}

    def _dispatch(self, method: str, params: dict) -> Any:
        if method == "initialize":
            requested = params.get("protocolVersion")
            protocol = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
            return {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": __version__},
                "instructions": INSTRUCTIONS,
            }
        if method == "ping":
            return {}
        if method.startswith("notifications/"):
            return {}
        if method == "tools/list":
            return {"tools": [tool.descriptor() for tool in self.allowed_tools()]}
        if method == "tools/call":
            return self._call_tool(params)
        raise JsonRpcError(-32601, f"Method not found: {method}")

    def _call_tool(self, params: dict) -> dict:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise JsonRpcError(-32602, "Invalid params: tool name is required")
        tool = TOOLS.get(name)
        if tool is None:
            raise JsonRpcError(-32602, f"Unknown tool: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise JsonRpcError(-32602, "Invalid params: arguments must be an object")

        if not tool.scopes <= self.scopes:
            return self._tool_error({
                "code": "PERMISSION_DENIED",
                "message": f"Tool '{name}' requires scope(s) {sorted(tool.scopes)}; "
                           f"profile '{self.profile}' grants {sorted(self.scopes)}.",
                "hint": "Ask an operator to run the MCP server with a stronger profile "
                        "(workflow_author for drafting, operator for publish/run).",
            })
        try:
            data = call_tool(tool, self.client, arguments, self.scopes)
        except InputError as exc:
            return self._tool_error({"code": "INVALID_INPUT", "message": exc.message})
        except ApiError as exc:
            return self._tool_error(exc.to_dict())
        except Exception as exc:  # noqa: BLE001 - normalize unexpected handler failures
            return self._tool_error({
                "code": "INTERNAL_ERROR",
                "message": f"{type(exc).__name__}: {exc}",
            })
        return self._tool_success(name, data)

    @staticmethod
    def _dump(payload: dict) -> tuple[str, bool]:
        text = json.dumps(redact(payload), ensure_ascii=False, default=str)
        truncated = len(text) > MAX_TEXT_CHARS
        if truncated:
            payload = {
                "ok": payload.get("ok"),
                "truncated": True,
                "note": f"Response exceeded {MAX_TEXT_CHARS} characters. Use pagination or a "
                        "narrower query.",
                "preview": text[:MAX_TEXT_CHARS],
            }
            text = json.dumps(payload, ensure_ascii=False)
        return text, truncated

    def _tool_success(self, name: str, data: Any) -> dict:
        payload = {"ok": True, "tool": name, "data": data}
        text, _ = self._dump(payload)
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": payload,
            "isError": False,
        }

    def _tool_error(self, error: dict) -> dict:
        payload = {"ok": False, "error": error}
        text, _ = self._dump(payload)
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": payload,
            "isError": True,
        }


# --------------------------------------------------------------------------
# Streamable HTTP helper (used by the tools server and standalone mode)
# --------------------------------------------------------------------------
def process_http(config: dict, method: str, body: bytes = b"") -> tuple[int, dict[str, str], bytes]:
    """Handle one HTTP request for the MCP endpoint.

    ``config`` carries base_url/token/profile. Returns (status, headers, body).
    """
    method = method.upper()
    if method == "OPTIONS":
        return 204, {"Allow": "POST, OPTIONS"}, b""
    if method != "POST":
        data = json.dumps({"error": "Use POST for MCP Streamable HTTP"}).encode("utf-8")
        return 405, {"Allow": "POST, OPTIONS", "Content-Type": "application/json",
                     "Content-Length": str(len(data))}, data

    server = McpServer(
        config.get("base_url", "http://127.0.0.1:8000"),
        token=config.get("token", ""),
        profile=config.get("profile", DEFAULT_PROFILE),
        timeout=float(config.get("timeout", 30.0)),
    )
    try:
        payload = json.loads(body.decode("utf-8")) if body else None
    except (ValueError, UnicodeDecodeError):
        data = json.dumps(McpServer._error(None, -32700, "Parse error")).encode("utf-8")
        return 400, {"Content-Type": "application/json", "Content-Length": str(len(data))}, data
    if payload is None:
        data = json.dumps(McpServer._error(None, -32600, "Invalid Request: empty body")).encode("utf-8")
        return 400, {"Content-Type": "application/json", "Content-Length": str(len(data))}, data

    result = server.handle_payload(payload)
    if result is None:
        return 202, {"Content-Length": "0"}, b""
    data = json.dumps(result, ensure_ascii=False, default=str).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(data)),
    }
    return 200, headers, data
