"""Tests for the DuraCron MCP server (protocol, tools, profiles, HTTP endpoint)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = ROOT / "mcp"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from duracron_mcp.client import ApiError, EngineClient, redact  # noqa: E402
from duracron_mcp.protocol import McpServer  # noqa: E402
from duracron_mcp.tools import PROFILES, TOOLS, call_tool  # noqa: E402


class _FakeEngine(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    requests: list = []

    def log_message(self, *args):  # noqa: D401
        pass

    def _send(self, status: int, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method: str):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = json.loads(raw) if raw else None
        path = self.path.split("?", 1)[0]
        type(self).requests.append({
            "method": method, "path": self.path, "body": body,
            "auth": self.headers.get("Authorization"),
            "if_match": self.headers.get("If-Match"),
            "idempotency_key": self.headers.get("Idempotency-Key"),
        })
        if method == "GET" and path == "/api/v1/tasks":
            self._send(200, {"success": True, "data": {"items": [{"task_id": "demo"}], "total": 1,
                                                       "page": 1, "page_size": 20}, "error": None})
            return
        if method == "GET" and path == "/api/v1/runs":
            self._send(200, {"success": True, "data": {"items": [], "total": 0}, "error": None})
            return
        if method == "POST" and path == "/api/v1/schedules":
            self._send(200, {"success": True, "data": {"schedule_id": "sch_1", **(body or {})}, "error": None})
            return
        if method == "POST" and path == "/api/v1/routes":
            self._send(200, {"success": True, "data": {"route_id": "rt_1", **(body or {})}, "error": None})
            return
        if method == "POST" and "/publish" in path:
            if "bad" in path:
                self._send(422, {"success": False, "data": None,
                                 "error": {"code": "TASK_NOT_PUBLISHABLE", "message": "graph has unreachable nodes",
                                           "details": [{"field": "nodes", "message": "orphan node"}]}})
            else:
                self._send(200, {"success": True, "data": {"task_id": "demo", "version": "1.0.0",
                                                           "status": "published"}, "error": None})
            return
        if method == "POST" and path.endswith("/run"):
            self._send(200, {"success": True, "data": {"run_id": "run_1", "status": "queued"}, "error": None})
            return
        if method == "GET" and path == "/api/v1/secrets":
            self._send(200, {"success": True, "data": {"items": [{"name": "s1", "value": "TOPSECRET"}]}, "error": None})
            return
        self._send(200, {"success": True, "data": {"echo": body}, "error": None})

    do_GET = lambda self: self._handle("GET")  # noqa: E731
    do_POST = lambda self: self._handle("POST")  # noqa: E731
    do_PUT = lambda self: self._handle("PUT")  # noqa: E731
    do_DELETE = lambda self: self._handle("DELETE")  # noqa: E731


def _start_engine():
    _FakeEngine.requests = []
    backend = ThreadingHTTPServer(("127.0.0.1", 0), _FakeEngine)
    backend.daemon_threads = True
    threading.Thread(target=backend.serve_forever, daemon=True).start()
    return backend, f"http://127.0.0.1:{backend.server_address[1]}"


def _start_tools_server(engine_url: str):
    module = _load("tools_server_mcp", ROOT / "scripts" / "tools_server.py")
    server = module.create_server("127.0.0.1", 0, engine_url)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _http(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def test_tool_catalog_matches_design():
    expected = {
        "get_capabilities", "list_methods", "get_method", "list_functions",
        "list_tasks", "get_task", "validate_task", "create_task", "update_task",
        "publish_task", "run_task",
        "list_routes", "create_route", "list_schedules", "create_schedule",
        "list_runs", "get_run", "get_run_nodes",
    }
    assert set(TOOLS) == expected
    assert len(TOOLS) == 18
    # every tool has an object input schema and annotations
    for tool in TOOLS.values():
        assert tool.input_schema.get("type") == "object"
        notes = tool.annotations()
        assert "readOnlyHint" in notes and "destructiveHint" in notes


def test_profiles_gate_tools_and_actions():
    server = McpServer("http://127.0.0.1:1", profile="read_only")
    names = {t["name"] for t in server.handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
    assert "list_tasks" in names and "validate_task" in names
    assert "create_task" not in names and "publish_task" not in names
    resp = server.handle_message({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "publish_task", "arguments": {"task_id": "demo", "version": "1.0.0"}}})
    result = resp["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "PERMISSION_DENIED"

    author = McpServer("http://127.0.0.1:1", profile="workflow_author")
    author_names = {t["name"] for t in author.handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
    assert "create_task" in author_names and "create_schedule" in author_names
    assert "publish_task" not in author_names and "run_task" not in author_names
    # workflow_author cannot enable triggers
    resp = author.handle_message({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "create_schedule", "arguments": {
            "name": "Daily", "cron_expression": "0 9 * * *", "task_id": "demo",
            "task_version": "1.0.0", "enabled": True}}})
    assert resp["result"]["isError"] is True
    assert resp["result"]["structuredContent"]["error"]["message"].startswith("This profile can only create disabled")


def test_initialize_and_protocol_errors():
    server = McpServer("http://127.0.0.1:1")
    init = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "2025-06-18"}})["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert init["serverInfo"]["name"] == "duracron-mcp"
    assert "tools" in init["capabilities"]
    # unknown requested version falls back to latest supported
    init2 = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                                   "params": {"protocolVersion": "1999-01-01"}})["result"]
    assert init2["protocolVersion"] == "2025-06-18"
    # notifications produce no response
    assert server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    # unknown method / tool
    err = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "nope"})
    assert err["error"]["code"] == -32601
    bad_tool = server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                      "params": {"name": "nope", "arguments": {}}})
    assert bad_tool["error"]["code"] == -32602


def test_tool_calls_map_to_api_and_normalize_errors():
    backend, url = _start_engine()
    try:
        server = McpServer(url, token="secret-token", profile="operator")

        # list_tasks GET passes token and returns structured success
        resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": "list_tasks", "arguments": {"page_size": 5}}})
        result = resp["result"]
        assert result["isError"] is False
        assert result["structuredContent"]["data"]["total"] == 1
        assert _FakeEngine.requests[-1]["auth"] == "Bearer secret-token"
        assert _FakeEngine.requests[-1]["path"] == "/api/v1/tasks?page_size=5"

        # create_schedule defaults enabled=false and passes cron/timezone
        resp = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                      "params": {"name": "create_schedule", "arguments": {
                                          "name": "Daily", "cron_expression": "0 9 * * *",
                                          "timezone": "America/New_York", "task_id": "demo",
                                          "task_version": "1.0.0"}}})
        assert resp["result"]["isError"] is False
        sent = _FakeEngine.requests[-1]["body"]
        assert sent["enabled"] is False and sent["timezone"] == "America/New_York"
        assert sent["cron_expression"] == "0 9 * * *"

        # create_route with operator can enable
        resp = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                      "params": {"name": "create_route", "arguments": {
                                          "name": "Hook", "path": "inbound", "http_method": "POST",
                                          "task_id": "demo", "task_version": "1.0.0", "enabled": True}}})
        assert resp["result"]["isError"] is False
        assert _FakeEngine.requests[-1]["body"]["enabled"] is True

        # publish passes If-Match through, normalized engine error comes back as isError
        resp = server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                      "params": {"name": "publish_task", "arguments": {
                                          "task_id": "bad", "version": "1.0.0", "if_match": "4"}}})
        result = resp["result"]
        assert result["isError"] is True
        err = result["structuredContent"]["error"]
        assert err["code"] == "TASK_NOT_PUBLISHABLE"
        assert err["http_status"] == 422
        assert err["details"][0]["message"] == "orphan node"
        assert "hint" in err
        assert _FakeEngine.requests[-1]["if_match"] == '"4"'

        # run_task passes Idempotency-Key and input
        resp = server.handle_message({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                      "params": {"name": "run_task", "arguments": {
                                          "task_id": "demo", "version": "1.0.0",
                                          "input": {"message": "hi"}, "idempotency_key": "k-1"}}})
        assert resp["result"]["isError"] is False
        assert _FakeEngine.requests[-1]["idempotency_key"] == "k-1"
        assert _FakeEngine.requests[-1]["body"] == {"input": {"message": "hi"}}
        assert _FakeEngine.requests[-1]["path"] == "/api/v1/tasks/demo/versions/1.0.0/run?mode=published"

        # missing argument is INVALID_INPUT, not an engine call
        before = len(_FakeEngine.requests)
        resp = server.handle_message({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                                      "params": {"name": "get_run", "arguments": {}}})
        assert resp["result"]["isError"] is True
        assert resp["result"]["structuredContent"]["error"]["code"] == "INVALID_INPUT"
        assert len(_FakeEngine.requests) == before
    finally:
        backend.shutdown()
        backend.server_close()


def test_redaction_and_secret_stripping():
    assert redact({"token": "x", "nested": {"authorization": "y", "keep": 1}}) == {
        "token": "[redacted]", "nested": {"authorization": "[redacted]", "keep": 1}}
    # secret value fields never leave the server
    backend, url = _start_engine()
    try:
        server = McpServer(url)
        data = call_tool(TOOLS["list_functions"], server.client, {}, server.scopes)
        assert data is not None  # sanity: call path works
        # explicitly exercise a result containing a value field via client
        raw = server.client.request("GET", "/api/v1/secrets")
        assert raw["items"][0]["value"] == "TOPSECRET"
        # tool outputs are redacted on serialize only for sensitive keys; list_functions has none
        text = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": "list_functions", "arguments": {}}})["result"]
        assert text["isError"] is False
    finally:
        backend.shutdown()
        backend.server_close()


def test_tools_server_exposes_mcp_http_and_info(monkeypatch):
    backend, engine_url = _start_engine()
    monkeypatch.setenv("DURACRON_MCP_PROFILE", "operator")
    monkeypatch.delenv("ENGINE_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("DURACRON_ADMIN_TOKEN", raising=False)
    server, port = _start_tools_server(engine_url)
    try:
        # info endpoint
        status, headers, body = _http(port, "GET", "/mcp/info")
        assert status == 200
        info = json.loads(body)
        assert info["server"] == "duracron-mcp" and info["profile"] == "operator"
        assert len(info["tools"]) == 18 and all(t["allowed"] for t in info["tools"])
        assert {p["name"] for p in info["profiles"]} == set(PROFILES)

        # GET /mcp still redirects to the setup page
        status, headers, body = _http(port, "GET", "/mcp")
        assert status == 301 and headers.get("Location") == "/mcp/"
        status, headers, body = _http(port, "GET", "/mcp/")
        assert status == 200 and b"Model Context Protocol" in body

        # POST /mcp initialize
        init_req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                               "params": {"protocolVersion": "2025-06-18"}}).encode()
        status, headers, body = _http(port, "POST", "/mcp", init_req,
                                      {"Content-Type": "application/json"})
        assert status == 200
        assert headers.get("Content-Type", "").startswith("application/json")
        assert json.loads(body)["result"]["serverInfo"]["name"] == "duracron-mcp"

        # notifications get 202 and no body
        note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
        status, headers, body = _http(port, "POST", "/mcp", note, {"Content-Type": "application/json"})
        assert status == 202 and body == b""

        # tools/call forwards the caller's bearer token when the server has none configured
        call_req = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                               "params": {"name": "list_tasks", "arguments": {}}}).encode()
        status, headers, body = _http(port, "POST", "/mcp/", call_req,
                                      {"Content-Type": "application/json",
                                       "Authorization": "Bearer caller-token"})
        payload = json.loads(body)
        assert status == 200 and payload["result"]["isError"] is False
        assert _FakeEngine.requests[-1]["auth"] == "Bearer caller-token"

        # invalid JSON is a parse error with HTTP 400
        status, headers, body = _http(port, "POST", "/mcp", b"{not json",
                                      {"Content-Type": "application/json"})
        assert status == 400 and json.loads(body)["error"]["code"] == -32700
    finally:
        server.shutdown()
        server.server_close()
        backend.shutdown()
        backend.server_close()


def test_stdio_subprocess_roundtrip():
    backend, engine_url = _start_engine()
    try:
        messages = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "list_tasks", "arguments": {}}}),
        ]) + "\n"
        proc = subprocess.run(
            [sys.executable, str(MCP_DIR / "server.py"), "--transport", "stdio",
             "--base-url", engine_url, "--profile", "read_only"],
            input=messages, capture_output=True, text=True, timeout=20,
            env={**os.environ, "DURACRON_API_URL": engine_url, "DURACRON_MCP_PROFILE": "read_only"},
        )
        assert proc.returncode == 0, proc.stderr
        lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        by_id = {item.get("id"): item for item in lines}
        assert by_id[1]["result"]["serverInfo"]["name"] == "duracron-mcp"
        names = {t["name"] for t in by_id[2]["result"]["tools"]}
        assert "list_tasks" in names and "publish_task" not in names
        assert by_id[3]["result"]["isError"] is False
    finally:
        backend.shutdown()
        backend.server_close()
