"""Tests for the bundled debug console static/proxy server."""
from __future__ import annotations

import http.client
import importlib.util
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_module():
    path = ROOT / "scripts" / "tools_server.py"
    spec = importlib.util.spec_from_file_location("tools_server", path)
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


def header_is_js(headers: dict) -> bool:
    return headers.get("Content-Type", "").startswith("text/javascript")


def _request(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def test_tools_server_serves_static_and_proxies_api(tmp_path):
    module = _load_module()
    console_root = tmp_path / "console"
    console_root.mkdir()
    (console_root / "index.html").write_text("<html>console</html>", encoding="utf-8")
    (console_root / "js").mkdir()
    (console_root / "js" / "app.js").write_text("console.log(1);", encoding="utf-8")
    (console_root / "tests").mkdir()
    (console_root / "tests" / "fixture.html").write_text("<html>internal fixture</html>", encoding="utf-8")
    (console_root / "tests" / "engine_smoke.py").write_text("print('internal')", encoding="utf-8")
    (console_root / "README.md").write_text("internal docs", encoding="utf-8")

    classic_root = tmp_path / "debugger"
    classic_root.mkdir()
    (classic_root / "index.html").write_text("<html>classic</html>", encoding="utf-8")
    (classic_root / "js").mkdir()
    (classic_root / "js" / "app.js").write_text("console.log(2);", encoding="utf-8")
    (classic_root / "tests").mkdir()
    (classic_root / "tests" / "fixture.html").write_text("<html>classic fixture</html>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    backend = ThreadingHTTPServer(("127.0.0.1", 0), _Backend)
    backend.daemon_threads = True
    backend_thread = threading.Thread(target=backend.serve_forever, daemon=True)
    backend_thread.start()

    server = module.create_server(
        "127.0.0.1",
        0,
        f"http://127.0.0.1:{backend.server_address[1]}",
        console_root,
        classic_root,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        # The landing page owns /; the console lives under /console/.
        status, headers, body = _request(port, "GET", "/")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/html")
        assert b"DuraCron" in body

        status, headers, body = _request(port, "GET", "/console")
        assert status == 301 and headers.get("Location") == "/console/"
        status, headers, body = _request(port, "GET", "/console/")
        assert status == 200
        assert body.decode() == "<html>console</html>"
        assert headers.get("Content-Type", "").startswith("text/html")

        status, headers, body = _request(port, "GET", "/console/js/app.js")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/javascript")

        # The classic debugger stays available under /debugger/.
        status, headers, body = _request(port, "GET", "/debugger/")
        assert status == 200
        assert body.decode() == "<html>classic</html>"
        status, headers, body = _request(port, "GET", "/debugger")
        assert status == 301 and headers.get("Location") == "/debugger/"
        status, headers, body = _request(port, "GET", "/debugger/js/app.js")
        assert status == 200
        assert header_is_js(headers)
        status, headers, body = _request(port, "GET", "/debugger/tests/fixture.html")
        assert headers.get("Content-Type", "").startswith("application/json")
        assert json.loads(body)["path"] == "/debugger/tests/fixture.html"

        # The standalone Plugin Builder lives at /plugin-builder/ beside /console/.
        status, headers, body = _request(port, "GET", "/plugin-builder")
        assert status == 301 and headers.get("Location") == "/plugin-builder/"
        status, headers, body = _request(port, "GET", "/plugin-builder/")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/html")
        assert b"Plugin Builder" in body
        status, headers, body = _request(port, "GET", "/plugin-builder/js/plugin-builder.js")
        assert status == 200 and header_is_js(headers)
        status, headers, body = _request(port, "GET", "/plugin-builder/css/plugin-builder.css")
        assert status == 200 and headers.get("Content-Type", "").startswith("text/css")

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

        # Docs and test helpers inside the static root are not exposed either.
        for path in ("/console/tests/fixture.html", "/console/tests/engine_smoke.py", "/console/README.md"):
            status, headers, body = _request(port, "GET", path)
            assert headers.get("Content-Type", "").startswith("application/json"), path
            payload = json.loads(body)
            assert payload["method"] == "GET" and payload["path"] == path

        # HEAD is proxied as an upstream GET and returns headers without a body.
        status, headers, body = _request(port, "HEAD", "/healthz")
        assert status == 200
        assert body == b""
        assert headers.get("X-Backend") == "yes"
        assert int(headers.get("Content-Length", "0")) > 0

        # Absolute-form request targets are converted to origin-form before proxying.
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(
                b"GET http://127.0.0.1:8000/healthz?x=1 HTTP/1.0\r\n"
                b"Host: 127.0.0.1:8000\r\n\r\n"
            )
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        head, _, raw_body = b"".join(chunks).partition(b"\r\n\r\n")
        assert head.split(b"\r\n", 1)[0].startswith(b"HTTP/1.0 200")
        payload = json.loads(raw_body)
        assert payload["method"] == "GET" and payload["path"] == "/healthz?x=1"
    finally:
        server.shutdown()
        server.server_close()
        backend.shutdown()
        backend.server_close()


def test_static_assets_without_backend():
    module = _load_module()
    handler = module.make_handler(module.DEFAULT_STATIC_DIR, "127.0.0.1", 1, module.CLASSIC_STATIC_DIR)
    request = object.__new__(handler)
    for url in ("/", "/console/", "/debugger/", "/plugin-builder/",
                "/plugin-builder/js/plugin-builder.js", "/plugin-builder/css/plugin-builder.css",
                "/console/assets/examples/catalog.json",
                "/console/assets/examples/inventory_plugin.zip"):
        request.path = url
        target, redirect = request._resolve_static()
        assert redirect is None and target is not None and target.is_file(), url
    assert module.CONTENT_TYPES[".zip"] == "application/zip"


def test_examples_http_responses_without_sockets():
    import io
    module = _load_module()
    handler = module.make_handler(module.DEFAULT_STATIC_DIR, "127.0.0.1", 1, module.CLASSIC_STATIC_DIR)

    class Connection:
        def makefile(self, *args):
            return io.BytesIO(f"GET /console/assets/examples/{asset.name} HTTP/1.0\r\n\r\n".encode())

        def sendall(self, data):
            response.extend(data)

    for asset in (module.DEFAULT_STATIC_DIR / "assets/examples").iterdir():
        if asset.suffix not in {".html", ".zip", ".json"}:
            continue
        response = bytearray()
        handler(Connection(), ("127.0.0.1", 0), None)
        headers, body = response.split(b"\r\n\r\n", 1)
        assert b"200 OK" in headers
        assert module.CONTENT_TYPES[asset.suffix].encode() in headers
        assert body == asset.read_bytes()


def test_console_deep_links_without_backend():
    module = _load_module()
    handler = module.make_handler(module.DEFAULT_STATIC_DIR, "127.0.0.1", 1)
    request = object.__new__(handler)
    for page in [*module.CONSOLE_PAGES, "tasks/new", "tasks/edit/t%2F1/v1",
                 "runs/run_123", "runs?status=failed&q=a%2Bb"]:
        request.path = "/console/" + page
        assert request._resolve_static() == (module.DEFAULT_STATIC_DIR / "index.html", None), page
    for path in ["/tasks", "/runs", "/console/js/missing.js", "/console/tests/fixture.html",
                 "/console/unknown", "/console/tasks/edit/id"]:
        request.path = path
        assert request._resolve_static() == (None, None), path


def test_documents_endpoint_serves_repo_docs(tmp_path):
    module = _load_module()
    static_root = tmp_path / "console"
    static_root.mkdir()
    (static_root / "index.html").write_text("<html>console</html>", encoding="utf-8")
    docs_root = tmp_path / "docs"
    (docs_root / "images").mkdir(parents=True)
    (docs_root / "mechanics.md").write_text(
        "# DuraCron Mechanics\n\nExplains plugin uninstall and durable runs.\n",
        encoding="utf-8",
    )
    (docs_root / "guide.md").write_text("# Guide\n\nA short guide.\n", encoding="utf-8")
    (docs_root / "images" / "diagram.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (tmp_path / "secret.md").write_text("secret", encoding="utf-8")

    server = module.create_server(
        "127.0.0.1", 0, "http://127.0.0.1:9", static_root, None, docs_root,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        status, headers, body = _request(port, "GET", "/documents")
        assert status == 301 and headers.get("Location") == "/documents/"

        status, headers, body = _request(port, "GET", "/documents/")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/html")
        assert b"/documents/docs.js" in body

        status, headers, body = _request(port, "GET", "/documents/docs.js")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/javascript")

        status, headers, body = _request(port, "GET", "/documents/docs.css")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/css")

        status, headers, body = _request(port, "GET", "/documents/index.json")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("application/json")
        payload = json.loads(body)
        ids = [doc["id"] for doc in payload["documents"]]
        assert ids == ["mechanics", "guide"]
        first = payload["documents"][0]
        assert first["title"] == "DuraCron Mechanics"
        assert first["file"] == "mechanics.md"
        assert first["description"] == "Explains plugin uninstall and durable runs."
        assert first["group"] == "Core concepts"  # known doc keeps its configured group
        assert payload["documents"][1]["group"] == "Reference"  # unknown doc gets the default group

        status, headers, body = _request(port, "GET", "/documents/mechanics.md")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/markdown")
        assert b"# DuraCron Mechanics" in body

        status, headers, body = _request(port, "GET", "/documents/images/diagram.png")
        assert status == 200
        assert headers.get("Content-Type") == "image/png"
        assert body.startswith(b"\x89PNG")

        status, headers, body = _request(port, "GET", "/documents/missing.md")
        assert status == 404
        assert "unknown document" in json.loads(body)["error"]
    finally:
        server.shutdown()
        server.server_close()
