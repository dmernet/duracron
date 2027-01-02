"""Tests for the /skills/ section served by the tools server."""
from __future__ import annotations

import http.client
import importlib.util
import io
import json
import threading
import zipfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_module():
    path = ROOT / "scripts" / "tools_server.py"
    spec = importlib.util.spec_from_file_location("tools_server_skills", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _request(port: int, method: str, path: str):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


@contextmanager
def _serving():
    module = _load_module()
    server = module.create_server("127.0.0.1", 0, "http://127.0.0.1:9")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def test_skills_page_and_index():
    with _serving() as port:
        status, headers, body = _request(port, "GET", "/skills")
        assert status == 301 and headers.get("Location") == "/skills/"

        status, headers, body = _request(port, "GET", "/skills/")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/html")
        assert b"Agent Skills" in body

        status, headers, body = _request(port, "GET", "/skills/index.json")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("application/json")
        payload = json.loads(body)
        names = [s["name"] for s in payload["skills"]]
        assert names == ["duracron", "duracron-plugin"]
        by_name = {s["name"]: s for s in payload["skills"]}
        workflow = by_name["duracron"]
        assert workflow["title"] == "DuraCron workflow skill"
        assert workflow["description"].startswith("Author, validate, publish")
        assert workflow["zip"] == "/skills/duracron.zip"
        assert workflow["skill_md"] == "/skills/duracron/SKILL.md"
        assert {"SKILL.md", "scripts/dc_api.py", "references/api-reference.md"} <= set(workflow["files"])
        plugin = by_name["duracron-plugin"]
        assert plugin["description"].startswith("Author, validate, package")
        assert "references/manifest-reference.md" in plugin["files"]


def test_skill_zips_contain_a_single_top_level_folder():
    with _serving() as port:
        for name, expected in (
            ("duracron", {"duracron/SKILL.md", "duracron/scripts/dc_api.py",
                          "duracron/references/api-reference.md",
                          "duracron/references/workflow-patterns.md"}),
            ("duracron-plugin", {"duracron-plugin/SKILL.md",
                                 "duracron-plugin/references/context-api.md",
                                 "duracron-plugin/references/examples.md",
                                 "duracron-plugin/references/manifest-reference.md"}),
        ):
            status, headers, body = _request(port, "GET", f"/skills/{name}.zip")
            assert status == 200
            assert headers.get("Content-Type") == "application/zip"
            assert f'filename="{name}.zip"' in headers.get("Content-Disposition", "")
            with zipfile.ZipFile(io.BytesIO(body)) as zf:
                assert set(zf.namelist()) == expected
                assert zf.read(f"{name}/SKILL.md").decode("utf-8").startswith("---")


def test_skill_file_views():
    with _serving() as port:
        status, headers, body = _request(port, "GET", "/skills/duracron/SKILL.md")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/markdown")
        assert b"name: duracron" in body

        status, headers, body = _request(port, "GET", "/skills/duracron/scripts/dc_api.py")
        assert status == 200
        assert headers.get("Content-Type", "").startswith("text/plain")
        assert b"def " in body

        status, headers, body = _request(port, "GET", "/skills/duracron")
        assert status == 301 and headers.get("Location") == "/skills/duracron/SKILL.md"
        status, headers, body = _request(port, "GET", "/skills/duracron/")
        assert status == 301 and headers.get("Location") == "/skills/duracron/SKILL.md"


def test_unknown_skills_and_traversal_are_rejected():
    with _serving() as port:
        for path in (
            "/skills/nope.zip",
            "/skills/nope/SKILL.md",
            "/skills/skills_api.py",
            "/skills/index.html",
            "/skills/duracron/../../README.md",
            "/skills/duracron/..%2f..%2fREADME.md",
            "/skills/%2e%2e/scripts/tools_server.py",
            "/skills/../scripts/tools_server.py",
        ):
            status, headers, body = _request(port, "GET", path)
            if path == "/skills/index.html":
                assert status == 200
                continue
            assert status != 200, path
            assert b"_load_mcp" not in body, path
            assert b"# DuraCron Tools" not in body, path


def test_skills_api_parses_frontmatter():
    module = _load_module()
    api = module._load_skills()
    assert api.skill_names() == ["duracron", "duracron-plugin"]
    assert api.skill_info("duracron")["description"].startswith("Author, validate, publish")
    assert api.skill_info("nope") is None
    assert api.file_bytes("duracron", "SKILL.md") is not None
    assert api.file_bytes("duracron", "../skills_api.py") is None
