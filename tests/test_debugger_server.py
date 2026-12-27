"""Tests for the bundled debug console static/proxy server."""
from __future__ import annotations

import http.client
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_module():
    path = ROOT / "scripts" / "debugger_server.py"
    spec = importlib.util.spec_from_file_location("debugger_server", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _Backend(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):  # noqa: D401
        pass

    def _reply(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        payload = json.dumps({
            "method": self.command,
            "path": self.path,
            "body": body.decode("utf-8"),
            "auth": self.headers.get("Authorization"),
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Backend", "yes")
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _reply
    do_POST = _reply


def _request(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def test_debugger_server_serves_static_and_proxies_api(tmp_path):
    module = _load_module()
    debug_root = tmp_path / "debugger"
    debug_root.mkdir()
    (debug_root / "index.html").write_text("<html>console</html>", encoding="utf-8")
    (debug_root / "js").mkdir()
    (debug_root / "js" / "app.js").write_text("console.log(1);", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    backend = ThreadingHTTPServer(("127.0.0.1", 0), _Backend)
    backend.daemon_threads = True
    backend_thread = threading.Thread(target=backend.serve_forever, daemon=True)
    backend_thread.start()

    server = module.create_server(
        "127.0.0.1",
        0,
        f"http://127.0.0.1:{backend.server_address[1]}",
        debug_root,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        status, headers, body = _request(port, "GET", "/")
        assert status == 200
        assert body.decode() == "<html>console</html>"
        assert headers.get("Content-Type", "").startswith("text/html")

        status, headers, body = _request(port, "GET", "/js/app.js")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/javascript")

        # Non-static paths are proxied with method, query, headers and body.
        status, headers, body = _request(
            port,
            "POST",
            "/api/v1/tasks?x=1",
            body=b'{"a":1}',
            headers={"Authorization": "Bearer token", "Content-Type": "application/json"},
        )
        assert status == 200
        assert headers.get("X-Backend") == "yes"
        payload = json.loads(body)
        assert payload == {
            "method": "POST",
            "path": "/api/v1/tasks?x=1",
            "body": '{"a":1}',
            "auth": "Bearer token",
        }

        # Path traversal never serves files outside the static root; the proxy answers.
        status, headers, body = _request(port, "GET", "/%2e%2e/secret.txt")
        assert body != b"secret"
        assert headers.get("Content-Type", "").startswith("application/json")
        assert json.loads(body)["method"] == "GET"
    finally:
        server.shutdown()
        server.server_close()
        backend.shutdown()
        backend.server_close()
