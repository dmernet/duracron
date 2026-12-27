#!/usr/bin/env python3
"""Serve the static debug console and proxy API requests to the engine.

The container starts this server on port 8080 when ENGINE_DEBUGGER_ENABLED is
true (the default). Static files are served from the bundled tools/debugger
directory; every other request is proxied to the local Engine process, so the
console is same-origin and does not need CORS. Publishing port 8080 exposes the
same API as port 8000, so production deployments should not publish it or
should disable the console with ENGINE_DEBUGGER_ENABLED=false.
"""
from __future__ import annotations

import argparse
import http.client
import os
import posixpath
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATIC_DIR = ROOT / "tools" / "debugger"

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def _parse_backend(raw: str) -> tuple[str, int]:
    parsed = urlsplit(raw if "://" in raw else "http://" + raw)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError(f"unsupported backend URL: {raw!r}")
    return parsed.hostname, parsed.port or 80


def make_handler(static_dir: Path, backend_host: str, backend_port: int):
    static_root = static_dir.resolve()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"
        server_version = "DuraCronDebugConsole/1.0"

        def log_message(self, fmt: str, *args) -> None:  # noqa: N802
            sys.stdout.write("[debugger] " + (fmt % args) + "\n")
            sys.stdout.flush()

        # -- static files -------------------------------------------------
        def _resolve_static(self) -> Path | None:
            raw_path = unquote(urlsplit(self.path).path)
            norm = posixpath.normpath("/" + raw_path)
            if norm in ("/", "."):
                norm = "/index.html"
            if norm.endswith("/"):
                norm += "index.html"
            candidate = (static_root / norm.lstrip("/")).resolve()
            try:
                candidate.relative_to(static_root)
            except ValueError:
                return None
            if candidate.is_file():
                return candidate
            return None

        def _serve_static(self, target: Path, head_only: bool = False) -> None:
            data = target.read_bytes()
            ctype = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if not head_only:
                self.wfile.write(data)

        # -- proxy --------------------------------------------------------
        def _read_body(self) -> bytes:
            te = (self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in te:
                chunks = []
                while True:
                    line = self.rfile.readline(65536)
                    if not line:
                        break
                    size_text = line.split(b";", 1)[0].strip()
                    try:
                        size = int(size_text, 16)
                    except ValueError:
                        break
                    if size == 0:
                        while True:
                            trailer = self.rfile.readline(65536)
                            if trailer in (b"\r\n", b"\n", b""):
                                break
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.read(2)
                return b"".join(chunks)
            raw = self.headers.get("Content-Length")
            if raw:
                try:
                    length = int(raw)
                except ValueError:
                    return b""
                return self.rfile.read(length) if length > 0 else b""
            return b""

        def _proxy(self) -> None:
            body = self._read_body()
            headers = {}
            for key, value in self.headers.items():
                if key.lower() in HOP_BY_HOP or key.lower() == "host":
                    continue
                if key.lower() == "content-length":
                    continue
                headers[key] = value
            headers["Host"] = f"{backend_host}:{backend_port}"
            if body or self.command in ("POST", "PUT", "PATCH"):
                headers["Content-Length"] = str(len(body))
            conn = http.client.HTTPConnection(backend_host, backend_port, timeout=300)
            try:
                conn.request(self.command, self.path, body=body if body else None, headers=headers)
                resp = conn.getresponse()
                self.send_response(resp.status, resp.reason)
                for key, value in resp.getheaders():
                    lower = key.lower()
                    if lower in HOP_BY_HOP or lower == "content-length":
                        continue
                    self.send_header(key, value)
                length = resp.getheader("Content-Length")
                if length is not None:
                    self.send_header("Content-Length", length)
                self.end_headers()
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, http.client.HTTPException) as exc:
                message = f"DuraCron engine is not reachable on port {backend_port}: {exc}"
                try:
                    data = message.encode("utf-8")
                    self.send_response(502)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass
            finally:
                conn.close()

        # -- dispatch -----------------------------------------------------
        def _dispatch(self) -> None:
            if self.command in ("GET", "HEAD"):
                target = self._resolve_static()
                if target is not None:
                    self._serve_static(target, head_only=self.command == "HEAD")
                    return
            self._proxy()

        do_GET = _dispatch
        do_HEAD = _dispatch
        do_POST = _dispatch
        do_PUT = _dispatch
        do_PATCH = _dispatch
        do_DELETE = _dispatch
        do_OPTIONS = _dispatch

    return Handler


def create_server(host: str, port: int, backend_url: str, static_dir: Path = DEFAULT_STATIC_DIR) -> ThreadingHTTPServer:
    backend_host, backend_port = _parse_backend(backend_url)
    handler = make_handler(static_dir, backend_host, backend_port)
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("ENGINE_DEBUGGER_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ENGINE_DEBUGGER_PORT", "8080")))
    parser.add_argument(
        "--backend",
        default=os.environ.get(
            "ENGINE_DEBUGGER_BACKEND",
            f"http://127.0.0.1:{os.environ.get('ENGINE_PORT', '8000')}",
        ),
    )
    parser.add_argument("--static-dir", default=str(DEFAULT_STATIC_DIR))
    args = parser.parse_args(argv)
    server = create_server(args.host, args.port, args.backend, Path(args.static_dir))
    print(
        f"[debugger] serving {args.static_dir} on http://{args.host}:{args.port}/ "
        f"(API proxy -> {args.backend})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
