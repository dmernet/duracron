#!/usr/bin/env python3
"""Standalone DuraCron MCP server.

Two transports:
  --transport stdio   newline-delimited JSON-RPC over stdin/stdout (default; local clients)
  --transport http    Streamable HTTP on --host/--port (POST /mcp)

Configuration (CLI flag > environment variable > default):
  --base-url  DURACRON_API_URL        engine URL, default http://127.0.0.1:8000
  --token     DURACRON_ADMIN_TOKEN / ENGINE_ADMIN_TOKEN
  --profile   DURACRON_MCP_PROFILE    read_only | workflow_author | operator |
                                      plugin_developer | administrator (default operator)

Only the Python standard library is required.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from duracron_mcp import __version__  # noqa: E402
from duracron_mcp.protocol import (DEFAULT_PROFILE, PROFILES, McpServer,  # noqa: E402
                                   process_http)
from duracron_mcp.tools import TOOLS  # noqa: E402


def resolve_config(args: argparse.Namespace) -> dict:
    base_url = (args.base_url or os.environ.get("DURACRON_API_URL")
                or os.environ.get("ENGINE_DEBUGGER_BACKEND")
                or f"http://127.0.0.1:{os.environ.get('ENGINE_PORT', '8000')}")
    token = (args.token or os.environ.get("DURACRON_ADMIN_TOKEN")
             or os.environ.get("ENGINE_ADMIN_TOKEN") or "")
    profile = (args.profile or os.environ.get("DURACRON_MCP_PROFILE") or DEFAULT_PROFILE)
    if profile not in PROFILES:
        raise SystemExit(f"Unknown profile {profile!r}; choose one of: {', '.join(PROFILES)}")
    return {"base_url": base_url, "token": token, "profile": profile, "timeout": args.timeout}


def run_stdio(config: dict) -> int:
    server = McpServer(config["base_url"], token=config["token"], profile=config["profile"],
                       timeout=config["timeout"])
    stdin = sys.stdin
    stdout = sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            try:
                response = server.handle_payload(payload)
            except Exception as exc:  # noqa: BLE001 - keep the transport alive
                response = {"jsonrpc": "2.0", "id": None,
                            "error": {"code": -32603, "message": f"Internal error: {exc}"}}
        if response is None:
            continue
        stdout.write(json.dumps(response, ensure_ascii=False, default=str) + "\n")
        stdout.flush()
    return 0


def make_http_handler(config: dict):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"
        server_version = f"DuraCronMCP/{__version__}"

        def log_message(self, fmt: str, *args) -> None:  # noqa: N802
            sys.stderr.write("[duracron-mcp] " + (fmt % args) + "\n")

        def _send(self, status: int, headers: dict, body: bytes) -> None:
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _request_headers(self) -> dict:
            return {k.lower(): v for k, v in self.headers.items()}

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            cfg = dict(config)
            if not cfg.get("token"):
                auth = self.headers.get("Authorization") or ""
                if auth.lower().startswith("bearer "):
                    cfg["token"] = auth[7:].strip()
            status, headers, data = process_http(cfg, "POST", body)
            self._send(status, headers, data)

        def do_OPTIONS(self) -> None:  # noqa: N802
            status, headers, data = process_http(config, "OPTIONS")
            self._send(status, headers, data)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/", "/mcp", "/mcp/info", "/info"):
                server = McpServer(config["base_url"], token=config["token"],
                                   profile=config["profile"], timeout=config["timeout"])
                payload = json.dumps(server.info(), ensure_ascii=False).encode("utf-8")
                self._send(200, {"Content-Type": "application/json; charset=utf-8",
                                 "Content-Length": str(len(payload))}, payload)
                return
            self._send(404, {"Content-Type": "application/json", "Content-Length": "9"},
                       b'{"e":404}')

        def do_DELETE(self) -> None:  # noqa: N802
            self._send(405, {"Allow": "POST, OPTIONS"}, b"")

    return Handler


def run_http(config: dict, host: str, port: int) -> int:
    server = ThreadingHTTPServer((host, port), make_http_handler(config))
    server.daemon_threads = True
    print(f"[duracron-mcp] Streamable HTTP on http://{host}:{port}/mcp "
          f"(backend {config['base_url']}, profile {config['profile']})",
          file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DuraCron MCP server (stdio or Streamable HTTP)")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--base-url", help="Engine URL (default env DURACRON_API_URL or http://127.0.0.1:8000)")
    parser.add_argument("--token", help="Engine admin token (default env DURACRON_ADMIN_TOKEN / ENGINE_ADMIN_TOKEN)")
    parser.add_argument("--profile", help="Permission profile (default env DURACRON_MCP_PROFILE or operator)")
    parser.add_argument("--timeout", type=float, default=30.0, help="Engine request timeout in seconds")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP transport bind host")
    parser.add_argument("--port", type=int, default=8090, help="HTTP transport port")
    parser.add_argument("--info", action="store_true", help="Print server/tool/profile info as JSON and exit")
    parser.add_argument("--version", action="version", version=f"duracron-mcp {__version__}")
    args = parser.parse_args(argv)

    if args.info:
        config = resolve_config(args)
        server = McpServer(config["base_url"], token=config["token"], profile=config["profile"])
        print(json.dumps(server.info(), indent=2, ensure_ascii=False))
        return 0

    config = resolve_config(args)
    if args.transport == "http":
        return run_http(config, args.host, args.port)
    return run_stdio(config)


if __name__ == "__main__":
    raise SystemExit(main())
