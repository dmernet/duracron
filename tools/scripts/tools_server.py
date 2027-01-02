#!/usr/bin/env python3
"""Serve the static web apps and proxy API requests to the engine.

Routes:
  /            landing page (overview and links)
  /console/    Tools console
  /debugger/   classic debugger workbench
  /mcp/        MCP setup page
  /plugin-builder/  standalone browser-side plugin authoring page
  /skills/     agent skills: browser page, index.json, <name>.zip, file views
  /documents/  standalone Documents page + docs/ sources (index.json, Markdown, images)
  /mcp         POST JSON-RPC endpoint (Streamable HTTP)
  /mcp/info    MCP server metadata (tools, profiles)
Everything else is proxied to the engine.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import posixpath
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATIC_DIR = ROOT / "console"
CLASSIC_STATIC_DIR = ROOT / "debugger"
LANDING_DIR = ROOT / "landing"
MCP_DIR = ROOT / "mcp"
PLUGIN_BUILDER_DIR = ROOT / "plugin-builder"
SKILLS_DIR = ROOT / "skills"
DOCUMENTS_DIR = ROOT / "documents"
EXAMPLES_PAGE_DIR = ROOT / "examples-page"
EXAMPLES_DATA_DIR = ROOT / "console" / "assets" / "examples"
DOCS_DIR = ROOT.parent / "docs"

# Match browser routes only. Static files and API calls keep their own handlers.
CONSOLE_PAGES = frozenset("""
    all overview tasks runs task-versions run-search routes schedules subscriptions
    queue events stats audit methods functions plugins bundles secrets artifacts
    tests database docs expressions examples tester mcp
""".split())


def _console_page(path: str) -> bool:
    parts = path.rstrip("/").split("/")
    return (
        (len(parts) == 1 and parts[0] in CONSOLE_PAGES)
        or (len(parts) == 2 and parts[0] == "runs" and bool(parts[1]))
        or parts == ["tasks", "new"]
        or (len(parts) == 4 and parts[:2] == ["tasks", "edit"] and all(parts[2:]))
    )


STATIC_ALLOWED = {"index.html", "css", "js", "assets"}

# Preferred order and sidebar grouping for the Documents page; other Markdown
# files in docs/ follow alphabetically under the default group. Titles and
# descriptions are derived from each file.
DOC_ORDER = (
    "introduction.md",
    "quick_start.md",
    "how_to.md",
    "use_cases.md",
    "mechanics.md",
    "nodes.md",
    "task_examples.md",
    "functions_expressions.md",
    "functions_reference.md",
    "architecture.md",
    "api.md",
    "plugin_dev.md",
    "developer-tools.md",
    "roadmap.md",
    "tools.md",
    "deployment.md",
    "response_kit_walkthrough.md",
)

DOC_GROUPS = {
    "introduction.md": "Start here",
    "quick_start.md": "Start here",
    "how_to.md": "Start here",
    "use_cases.md": "Start here",
    "mechanics.md": "Core concepts",
    "nodes.md": "Core concepts",
    "task_examples.md": "Core concepts",
    "functions_expressions.md": "Functions",
    "functions_reference.md": "Functions",
    "architecture.md": "Reference",
    "api.md": "Reference",
    "plugin_dev.md": "Reference",
    "developer-tools.md": "Reference",
    "roadmap.md": "Evolution",
    "tools.md": "Operate",
    "deployment.md": "Operate",
    "response_kit_walkthrough.md": "Operate",
}

DEFAULT_DOC_GROUP = "Reference"


def _doc_meta(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    title = path.stem.replace("_", " ").replace("-", " ").title()
    title_seen = False
    paragraph: list[str] = []
    for raw in lines:
        line = raw.strip()
        if line.startswith("# "):
            title = line[2:].strip()
            title_seen = True
            continue
        if not title_seen:
            continue
        if not line:
            if paragraph:
                break
            continue
        if line.startswith(("#", "```", "|", "-", "*", ">", "![](")) or re.match(r"^\d+\.\s", line):
            if paragraph:
                break
            continue
        paragraph.append(line)
        if len(" ".join(paragraph)) >= 190:
            break
    description = " ".join(paragraph)
    if len(description) > 190:
        description = description[:187].rstrip() + "..."
    return {
        "id": path.stem,
        "file": path.name,
        "title": title,
        "description": description,
        "group": DOC_GROUPS.get(path.name, DEFAULT_DOC_GROUP),
    }


def docs_index(docs_dir: Path) -> dict:
    """Return the ordered document catalog for docs/*.md."""
    if not docs_dir.is_dir():
        return {"documents": []}
    files = {path.name: path for path in docs_dir.glob("*.md") if path.is_file()}
    ordered = [name for name in DOC_ORDER if name in files]
    ordered += sorted(name for name in files if name not in ordered)
    return {"documents": [_doc_meta(files[name]) for name in ordered]}


def _mounts(static_root: Path, classic_root: Path | None) -> dict:
    """prefix -> (static dir, allowed top-level entries); parameters win over defaults."""
    mounts = {
        "/console/": (static_root, STATIC_ALLOWED),
        "/mcp/": (MCP_DIR.resolve(), STATIC_ALLOWED),
        "/plugin-builder/": (PLUGIN_BUILDER_DIR.resolve(), STATIC_ALLOWED),
        "/skills/": (SKILLS_DIR.resolve(), STATIC_ALLOWED),
    }
    if classic_root is not None:
        mounts["/debugger/"] = (classic_root, STATIC_ALLOWED)
    return mounts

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
    ".zip": "application/zip",
    ".json": "application/json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}

# Only browser assets are served from the static directories. Docs, tests and
# helper scripts that happen to live under a static directory are never exposed.


def _parse_backend(raw: str) -> tuple[str, int]:
    parsed = urlsplit(raw if "://" in raw else "http://" + raw)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError(f"unsupported backend URL: {raw!r}")
    return parsed.hostname, parsed.port or 80


MCP_ENDPOINTS = {"/mcp", "/mcp/", "/mcp/rpc"}


def _load_mcp():
    if str(MCP_DIR) not in sys.path:
        sys.path.insert(0, str(MCP_DIR))
    import duracron_mcp.protocol as protocol  # noqa: PLC0415
    return protocol


def _load_skills():
    if str(SKILLS_DIR) not in sys.path:
        sys.path.insert(0, str(SKILLS_DIR))
    import skills_api  # noqa: PLC0415
    return skills_api


def make_handler(static_dir: Path, backend_host: str, backend_port: int, classic_dir: Path | None = None,
                 docs_dir: Path | None = None):
    static_root = static_dir.resolve()
    classic_root = classic_dir.resolve() if classic_dir is not None else None
    docs_root = (docs_dir if docs_dir is not None else DOCS_DIR).resolve()
    docs_allowed = {path.name for path in docs_root.iterdir() if not path.name.startswith(".")} if docs_root.is_dir() else set()
    documents_root = DOCUMENTS_DIR.resolve()
    documents_allowed = {"index.html", "docs.css", "docs.js", "vendor"}
    examples_root = EXAMPLES_PAGE_DIR.resolve()
    examples_data_root = EXAMPLES_DATA_DIR.resolve()
    mounts = _mounts(static_root, classic_root)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"
        server_version = "DuraCronTools/1.0"

        def log_message(self, fmt: str, *args) -> None:  # noqa: N802
            sys.stdout.write("[tools] " + (fmt % args) + "\n")
            sys.stdout.flush()

        # -- static files -------------------------------------------------
        def _resolve_in(self, root: Path, rel_path: str, allowed: set[str]) -> Path | None:
            candidate = (root / rel_path).resolve()
            try:
                rel = candidate.relative_to(root)
            except ValueError:
                return None
            if not rel.parts or rel.parts[0] not in allowed:
                return None
            if candidate.suffix.lower() not in CONTENT_TYPES:
                return None
            if candidate.is_file():
                return candidate
            return None

        def _redirect(self, location: str) -> None:
            data = b""
            self.send_response(301)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _resolve_static(self) -> tuple[Path | None, str | None]:
            path = urlsplit(self.path).path
            # Split before decoding so an encoded slash stays inside its ID.
            if path.startswith("/console/") and _console_page(path[len("/console/"):]):
                return self._resolve_in(static_root, "index.html", STATIC_ALLOWED), None
            raw_path = unquote(path)
            norm = posixpath.normpath("/" + raw_path.lstrip("/"))
            # mount redirects: /console -> /console/ so relative assets resolve.
            # normpath strips the trailing slash, so compare against raw_path.
            for prefix in ("/console", "/debugger", "/mcp", "/plugin-builder", "/skills"):
                if norm == prefix and not raw_path.endswith("/"):
                    return None, prefix + "/"
            if norm == "/" or norm == "/index.html":
                return self._resolve_in(LANDING_DIR, "index.html", STATIC_ALLOWED), None
            for prefix, (root, allowed) in mounts.items():
                if norm.startswith(prefix.rstrip("/") + "/") or norm == prefix.rstrip("/"):
                    rel = norm[len(prefix.rstrip("/")) + 1:].lstrip("/") or "index.html"
                    return self._resolve_in(root, rel, allowed), None
            return None, None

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
            target = self.path
            if target.startswith(("http://", "https://")):
                parsed = urlsplit(target)
                target = parsed.path or "/"
                if parsed.query:
                    target += "?" + parsed.query
            head_only = self.command == "HEAD"
            upstream_method = "GET" if head_only else self.command
            conn = http.client.HTTPConnection(backend_host, backend_port, timeout=300)
            try:
                conn.request(upstream_method, target, body=body if body else None, headers=headers)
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
                if not head_only:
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

        # -- MCP (Streamable HTTP) ----------------------------------------
        def _mcp_config(self) -> dict:
            token = (os.environ.get("DURACRON_ADMIN_TOKEN")
                     or os.environ.get("ENGINE_ADMIN_TOKEN") or "")
            if not token:
                auth = self.headers.get("Authorization") or ""
                if auth.lower().startswith("bearer "):
                    token = auth[7:].strip()
            return {
                "base_url": f"http://{backend_host}:{backend_port}",
                "token": token,
                "profile": os.environ.get("DURACRON_MCP_PROFILE", "operator"),
                "timeout": 30.0,
            }

        def _send_json(self, status: int, payload: dict) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _handle_mcp(self) -> None:
            try:
                protocol = _load_mcp()
            except Exception as exc:  # noqa: BLE001 - MCP module missing/broken
                self._send_json(503, {"error": f"MCP server unavailable: {exc}"})
                return
            norm = posixpath.normpath("/" + unquote(urlsplit(self.path).path).lstrip("/"))
            if self.command == "GET" and norm == "/mcp/info":
                try:
                    server = protocol.McpServer(
                        self._mcp_config()["base_url"],
                        token=self._mcp_config()["token"],
                        profile=self._mcp_config()["profile"],
                    )
                    self._send_json(200, server.info())
                except ValueError as exc:
                    self._send_json(500, {"error": str(exc)})
                return
            if norm in MCP_ENDPOINTS:
                if self.command == "POST":
                    body = self._read_body()
                    status, headers, data = protocol.process_http(self._mcp_config(), "POST", body)
                elif self.command == "OPTIONS":
                    status, headers, data = protocol.process_http(self._mcp_config(), "OPTIONS")
                elif self.command == "GET":
                    self._send_json(405, {"error": "Use POST for MCP Streamable HTTP"})
                    return
                elif self.command == "DELETE":
                    self._send_json(405, {"error": "Sessions are not used; nothing to delete"})
                    return
                else:
                    self._send_json(405, {"error": "Method not allowed"})
                    return
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                if data:
                    self.wfile.write(data)
                return

        # -- documents (standalone reader + read-only repository docs/) ----
        def _handle_documents(self, norm: str) -> bool:
            if norm == "/documents":
                if not urlsplit(self.path).path.endswith("/"):
                    self._redirect("/documents/")
                    return True
                target = self._resolve_in(documents_root, "index.html", documents_allowed)
                if target is None:
                    self._send_json(404, {"error": "Documents page is unavailable"})
                else:
                    self._serve_static(target, head_only=self.command == "HEAD")
                return True
            if norm in ("/documents/docs.css", "/documents/docs.js") or norm.startswith("/documents/vendor/"):
                target = self._resolve_in(documents_root, norm[len("/documents/"):], documents_allowed)
                if target is None:
                    self._send_json(404, {"error": "Documents asset is unavailable"})
                else:
                    self._serve_static(target, head_only=self.command == "HEAD")
                return True
            if norm == "/documents/index.json":
                self._send_json(200, docs_index(docs_root))
                return True
            if not norm.startswith("/documents/"):
                return False
            rel = norm[len("/documents/"):]
            target = self._resolve_in(docs_root, rel, docs_allowed)
            if target is None:
                self._send_json(404, {"error": f"unknown document: {rel}"})
                return True
            self._serve_static(target, head_only=self.command == "HEAD")
            return True

        # -- examples (standalone page + bundled catalog / zips / json) ----
        def _handle_examples(self, norm: str) -> bool:
            if norm == "/examples":
                if not urlsplit(self.path).path.endswith("/"):
                    self._redirect("/examples/")
                    return True
            if norm in ("/examples", "/examples/", "/examples/index.html"):
                target = self._resolve_in(examples_root, "index.html", {"index.html"})
                if target is None:
                    self._send_json(404, {"error": "Examples page is unavailable"})
                else:
                    self._serve_static(target, head_only=self.command == "HEAD")
                return True
            if not norm.startswith("/examples/"):
                return False
            rel = norm[len("/examples/"):]
            target = self._resolve_in(examples_data_root, rel, {path.name for path in examples_data_root.iterdir() if not path.name.startswith(".")})
            if target is None:
                self._send_json(404, {"error": f"unknown example: {rel}"})
                return True
            self._serve_static(target, head_only=self.command == "HEAD")
            return True

        # -- skills (read-only bundle) ------------------------------------
        def _send_bytes(self, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _handle_skills(self, norm: str) -> bool:
            """Serve /skills/* API paths; return False to let the static page through."""
            if norm in ("/skills", "/skills/", "/skills/index.html"):
                return False
            if not norm.startswith("/skills/"):
                return False
            try:
                api = _load_skills()
            except Exception as exc:  # noqa: BLE001 - skills module missing/broken
                self._send_json(503, {"error": f"skills module unavailable: {exc}"})
                return True
            rel = norm[len("/skills/"):]
            if rel == "index.json":
                self._send_json(200, api.index_payload())
                return True
            name, _, rest = rel.partition("/")
            if not rest and name.endswith(".zip"):
                skill = name[:-4]
                data = api.zip_bytes(skill)
                if data is None:
                    self._send_json(404, {"error": f"unknown skill: {skill}"})
                    return True
                self._send_bytes(data, "application/zip", {
                    "Content-Disposition": f'attachment; filename="{skill}.zip"',
                })
                return True
            if not rest:
                if api.skill_info(name) is not None:
                    self._redirect(f"/skills/{name}/SKILL.md")
                else:
                    self._send_json(404, {"error": f"unknown skill: {name}"})
                return True
            found = api.file_bytes(name, rest)
            if found is None:
                self._send_json(404, {"error": f"unknown skill file: {rel}"})
                return True
            body, ctype = found
            self._send_bytes(body, ctype)
            return True

        # -- dispatch -----------------------------------------------------
        def _dispatch(self) -> None:
            norm = posixpath.normpath("/" + unquote(urlsplit(self.path).path).lstrip("/"))
            if self.command in ("POST", "OPTIONS", "DELETE") and norm in MCP_ENDPOINTS:
                self._handle_mcp()
                return
            if norm == "/mcp/rpc":
                self._handle_mcp()
                return
            if self.command in ("GET", "HEAD"):
                if norm == "/mcp/info":
                    self._handle_mcp()
                    return
                if norm == "/documents" or norm.startswith("/documents/"):
                    if self._handle_documents(norm):
                        return
                if norm == "/examples" or norm.startswith("/examples/"):
                    if self._handle_examples(norm):
                        return
                if norm == "/skills" or norm.startswith("/skills/"):
                    if self._handle_skills(norm):
                        return
                redirect = None
                target, redirect = self._resolve_static()
                if redirect:
                    self._redirect(redirect)
                    return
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


def create_server(
    host: str,
    port: int,
    backend_url: str,
    static_dir: Path = DEFAULT_STATIC_DIR,
    classic_dir: Path | None = CLASSIC_STATIC_DIR,
    docs_dir: Path | None = None,
) -> ThreadingHTTPServer:
    backend_host, backend_port = _parse_backend(backend_url)
    handler = make_handler(static_dir, backend_host, backend_port, classic_dir, docs_dir)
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
        f"[tools] landing at http://{args.host}:{args.port}/ | console at /console/ "
        f"(from {DEFAULT_STATIC_DIR}) | debugger at /debugger/ (from {CLASSIC_STATIC_DIR}) | "
        f"mcp at /mcp/ (Streamable HTTP endpoint POST /mcp, info GET /mcp/info) | "
        f"plugin-builder at /plugin-builder/ (from {PLUGIN_BUILDER_DIR}) | "
        f"skills at /skills/ (index GET /skills/index.json) | "
        f"documents at /documents/ (index GET /documents/index.json) | "
        f"API proxy -> {args.backend}",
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
