"""Tests for plugin-kit CLI: init, add-method, validate, test, build, upload."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "plugin-kit" / "plugin_kit.py"


def run_kit(*args: str, cwd: Path | None = None, input_text: str | None = None):
    return subprocess.run([sys.executable, str(KIT), *args], capture_output=True, text=True,
                          cwd=str(cwd) if cwd else None, input=input_text, timeout=30)


def test_init_validate_test_and_build(tmp_path):
    target = tmp_path / "basicp"
    res = run_kit("init", str(target), "--plugin-id", "acme.basic", "--name", "Basic Plugin",
                  "--description", "Demo plugin")
    assert res.returncode == 0, res.stderr
    manifest = json.loads((target / "manifest.json").read_text())
    assert manifest["plugin_id"] == "acme.basic"
    assert manifest["methods"][0]["method_id"] == "acme.basic.query"
    assert manifest["methods"][0]["entrypoint"] == "methods.query:execute"

    res = run_kit("validate", str(target))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "0 errors" in res.stdout

    res = run_kit("test", str(target), "--inputs", '{"query": " hello "}')
    assert res.returncode == 0, res.stdout + res.stderr
    assert "OK output matches output_schema" in res.stdout
    assert '"result": "hello"' in res.stdout
    assert "__METHOD_ID__" not in res.stdout  # placeholders were substituted at init

    # caches never leak into the built ZIP
    (target / "__pycache__").mkdir()
    (target / "__pycache__" / "junk.pyc").write_bytes(b"x")
    out = tmp_path / "out.zip"
    res = run_kit("build", str(target), "--out", str(out))
    assert res.returncode == 0, res.stdout + res.stderr
    with zipfile.ZipFile(out) as zf:
        names = sorted(zf.namelist())
    assert names == ["__init__.py", "manifest.json", "methods/__init__.py", "methods/query.py"]
    with zipfile.ZipFile(out) as zf:
        assert json.loads(zf.read("manifest.json"))["plugin_id"] == "acme.basic"


def test_add_method_and_multi_template_test(tmp_path):
    target = tmp_path / "multi"
    res = run_kit("init", str(target), "--plugin-id", "acme.multi", "--name", "Multi",
                  "--template", "multi")
    assert res.returncode == 0, res.stderr
    res = run_kit("test", str(target), "--method", "acme.multi.get",
                  "--inputs", '{"key": "demo"}')
    assert res.returncode == 0, res.stdout + res.stderr
    assert '"value": "value"' in res.stdout

    res = run_kit("add-method", str(target), "--method-id", "acme.multi.ping",
                  "--name", "Ping", "--description", "Return pong")
    assert res.returncode == 0, res.stderr
    manifest = json.loads((target / "manifest.json").read_text())
    assert any(m["method_id"] == "acme.multi.ping" for m in manifest["methods"])
    assert (target / "methods" / "ping.py").is_file()
    res = run_kit("validate", str(target))
    assert res.returncode == 0, res.stdout + res.stderr


def test_validate_reports_manifest_entrypoint_and_hygiene_errors(tmp_path):
    target = tmp_path / "bad"
    assert run_kit("init", str(target), "--plugin-id", "acme.bad").returncode == 0
    manifest_path = target / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["version"] = "not-semver"
    manifest["engine_api_version"] = "^9.0"
    manifest["methods"].append(dict(manifest["methods"][0]))  # duplicate method
    manifest["methods"][0]["entrypoint"] = "methods.query:missing"
    manifest_path.write_text(json.dumps(manifest))
    (target / ".env").write_text("API_KEY=123\n")

    res = run_kit("validate", str(target))
    assert res.returncode == 1, res.stdout + res.stderr
    assert "version: must be a semantic version" in res.stdout
    assert "engine_api_version" in res.stdout and "not compatible" in res.stdout
    assert "duplicate method" in res.stdout
    assert "no function named missing" in res.stdout
    assert ".env: looks like a credential file" in res.stdout

    # build refuses invalid packages
    res = run_kit("build", str(target), "--out", str(tmp_path / "x.zip"))
    assert res.returncode == 1 and not (tmp_path / "x.zip").exists()


def test_function_template_manifest_revision_2(tmp_path):
    target = tmp_path / "fn"
    res = run_kit("init", str(target), "--plugin-id", "acme_fn", "--name", "Fn",
                  "--template", "function")
    assert res.returncode == 0, res.stderr
    manifest = json.loads((target / "manifest.json").read_text())
    assert manifest["manifest_version"] == 2 and manifest["functions"][0]["function_id"] == "acme_fn.slugify"
    res = run_kit("validate", str(target))
    assert res.returncode == 0, res.stdout + res.stderr

    # incomplete function descriptor is rejected locally
    manifest["functions"][0].pop("examples")
    (target / "manifest.json").write_text(json.dumps(manifest))
    res = run_kit("validate", str(target))
    assert res.returncode == 1 and "examples: missing" in res.stdout


def test_rest_template_executes_against_local_endpoint(tmp_path):
    class Echo(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            data = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        target = tmp_path / "rest"
        assert run_kit("init", str(target), "--plugin-id", "acme.rest", "--name", "REST",
                       "--template", "rest").returncode == 0
        url = f"http://127.0.0.1:{srv.server_address[1]}/ping"
        res = run_kit("test", str(target), "--inputs", json.dumps({"url": url}))
        assert res.returncode == 0, res.stdout + res.stderr
        assert '"status": 200' in res.stdout
        assert '"ok": true' in res.stdout
    finally:
        srv.shutdown()
        srv.server_close()


def test_upload_multipart_and_enable_requires_confirmation(tmp_path):
    captured: list[dict] = []

    class UploadAPI(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, payload: dict):
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            captured.append({"path": self.path, "content_type": self.headers.get("Content-Type"),
                             "auth": self.headers.get("Authorization"), "body": body})
            if self.path == "/api/v1/plugins/upload":
                self._reply({"success": True, "data": {"plugin_id": "acme.basic", "version": "1.0.0",
                                                       "status": "uploaded"}, "error": None})
            else:
                self._reply({"success": True, "data": {"status": "enabled"}, "error": None})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), UploadAPI)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        target = tmp_path / "up"
        assert run_kit("init", str(target), "--plugin-id", "acme.basic").returncode == 0
        zpath = tmp_path / "up.zip"
        assert run_kit("build", str(target), "--out", str(zpath)).returncode == 0

        # plain upload: stored, not enabled
        res = run_kit("upload", str(zpath), "--url", base, "--token", "tok")
        assert res.returncode == 0, res.stdout + res.stderr
        assert "NOT enabled" in res.stdout
        first = captured[-1]
        assert first["path"] == "/api/v1/plugins/upload"
        assert first["auth"] == "Bearer tok"
        assert first["content_type"].startswith("multipart/form-data; boundary=")
        assert b'name="file"; filename="up.zip"' in first["body"]
        assert b"PK" in first["body"]

        # enabling without --yes uploads but refuses the enable call
        before = len(captured)
        res = run_kit("upload", str(zpath), "--url", base, "--enable")
        assert res.returncode == 2 and len(captured) == before + 1
        assert captured[-1]["path"] == "/api/v1/plugins/upload"
        assert "Refusing to enable without --yes" in res.stderr

        # explicit enable performs the second call
        res = run_kit("upload", str(zpath), "--url", base, "--enable", "--yes")
        assert res.returncode == 0, res.stdout + res.stderr
        assert captured[-1]["path"] == "/api/v1/plugins/acme.basic/versions/1.0.0/enable"
    finally:
        srv.shutdown()
        srv.server_close()
