#!/usr/bin/env python3
"""Tiny DuraCron management API helper for the duracron skill (stdlib only).

Environment:
  DURACRON_API_URL      engine base URL (default http://127.0.0.1:8000)
  DURACRON_ADMIN_TOKEN  admin bearer token (falls back to ENGINE_ADMIN_TOKEN)

Examples:
  dc_api.py capabilities                               # identity + meta summary
  dc_api.py call GET /api/v1/methods?page_size=100
  dc_api.py call POST /api/v1/tasks --body @task.json
  dc_api.py call PUT /api/v1/tasks/t/versions/1.0.0 --body @task.json --header 'If-Match: "3"'
  dc_api.py validate task.json --mode publish
  dc_api.py run t 1.0.0 --input '{"message":"hi"}' --idempotency-key k1
  dc_api.py diagnose run_abc123
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def base_url() -> str:
    return (os.environ.get("DURACRON_API_URL") or "http://127.0.0.1:8000").rstrip("/")


def token() -> str:
    return os.environ.get("DURACRON_ADMIN_TOKEN") or os.environ.get("ENGINE_ADMIN_TOKEN") or ""


def call(method: str, path: str, body=None, headers: dict | None = None, timeout: float = 30.0):
    url = base_url() + path
    hdrs = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    tok = token()
    if tok:
        hdrs["Authorization"] = "Bearer " + tok
    for key, value in (headers or {}).items():
        hdrs[key] = str(value)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except urllib.error.URLError as exc:
        return {"ok": False, "status": 0, "error": {"code": "UNREACHABLE", "message": str(exc.reason)}}
    text = raw.decode("utf-8", errors="replace") if raw else ""
    try:
        payload = json.loads(text) if text else {}
    except ValueError:
        return {"ok": status < 400, "status": status, "data": text[:2000]}
    if isinstance(payload, dict) and isinstance(payload.get("success"), bool):
        if payload["success"] and status < 400:
            return {"ok": True, "status": status, "data": payload.get("data")}
        return {"ok": False, "status": status, "error": payload.get("error")}
    if status >= 400:
        return {"ok": False, "status": status, "error": payload if isinstance(payload, dict) else {"message": text[:500]}}
    return {"ok": True, "status": status, "data": payload}


def load_body(raw: str | None):
    if raw is None:
        return None
    if raw == "-":
        return json.loads(sys.stdin.read())
    if raw.startswith("@"):
        with open(raw[1:], encoding="utf-8") as fh:
            return json.loads(fh.read() or "null")
    return json.loads(raw)


def parse_headers(items: list[str] | None) -> dict:
    out = {}
    for item in items or []:
        if ":" not in item:
            raise SystemExit(f"--header expects 'Name: value', got {item!r}")
        name, value = item.split(":", 1)
        out[name.strip()] = value.strip()
    return out


def emit(result) -> int:
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("call", help="Call any management endpoint")
    p.add_argument("method")
    p.add_argument("path", help="e.g. /api/v1/tasks or /webhooks/inbound")
    p.add_argument("--body", help="JSON text, @file or - for stdin")
    p.add_argument("--header", action="append")
    p.add_argument("--query", action="append", help="k=v pair")

    p = sub.add_parser("capabilities", help="GET /, /api/v1/meta, /healthz")
    p.add_argument("--catalogs", action="store_true", help="Also summarize methods, functions, plugins")

    p = sub.add_parser("validate", help="POST /api/v1/tasks/validate for a definition file")
    p.add_argument("file")
    p.add_argument("--mode", choices=["draft", "publish"], default="publish")

    p = sub.add_parser("run", help="POST /api/v1/tasks/{id}/versions/{version}/run")
    p.add_argument("task_id")
    p.add_argument("version")
    p.add_argument("--input", default="{}", help="JSON input object, @file or -")
    p.add_argument("--idempotency-key")
    p.add_argument("--mode", choices=["published", "draft"], default="published")

    p = sub.add_parser("diagnose", help="Summarize a run with its node executions")
    p.add_argument("run_id")

    args = parser.parse_args(argv)

    if args.cmd == "call":
        path = args.path
        if args.query:
            parts = [q.split("=", 1) for q in args.query]
            path += ("&" if "?" in path else "?") + urllib.parse.urlencode({k: v[0] if v else "" for k, v in parts})
        return emit(call(args.method, path, load_body(args.body), parse_headers(args.header)))

    if args.cmd == "capabilities":
        out = {"identity": call("GET", "/api/v1"), "meta": call("GET", "/api/v1/meta"),
               "health": call("GET", "/healthz")}
        if args.catalogs:
            for name, path in (("methods", "/api/v1/methods"), ("functions", "/api/v1/functions"),
                               ("plugins", "/api/v1/plugins")):
                res = call("GET", f"{path}?page_size=200")
                data = res.get("data") or {}
                out[name] = {"total": data.get("total"), "items": [
                    {k: item.get(k) for k in ("method_id", "version", "name", "signature", "provider_type", "status")
                     if item.get(k) is not None}
                    for item in (data.get("items") or [])]}
        return emit({"ok": True, "data": out})

    if args.cmd == "validate":
        with open(args.file, encoding="utf-8") as fh:
            definition = json.loads(fh.read())
        return emit(call("POST", f"/api/v1/tasks/validate?mode={args.mode}", definition))

    if args.cmd == "run":
        headers = {}
        if args.idempotency_key:
            headers["Idempotency-Key"] = args.idempotency_key
        body = {"input": load_body(args.input) or {}}
        return emit(call("POST", f"/api/v1/tasks/{urllib.parse.quote(args.task_id, safe='')}"
                                 f"/versions/{urllib.parse.quote(args.version, safe='')}/run?mode={args.mode}",
                         body, headers))

    if args.cmd == "diagnose":
        run = call("GET", f"/api/v1/runs/{urllib.parse.quote(args.run_id, safe='')}")
        nodes = call("GET", f"/api/v1/runs/{urllib.parse.quote(args.run_id, safe='')}/nodes?page_size=200")
        if not run.get("ok"):
            return emit(run)
        r = run.get("data") or {}
        items = ((nodes.get("data") or {}).get("items") or [])
        failed = [n for n in items if str(n.get("status", "")).lower() in
                  ("failed", "error", "business_error", "execution_error", "timeout", "cancelled")]
        out = {
            "run": {k: r.get(k) for k in ("run_id", "status", "task_id", "task_version", "trigger_source",
                                          "created_at", "started_at", "finished_at", "error") if k in r},
            "node_count": len(items),
            "failed_nodes": [
                {k: n.get(k) for k in ("node_id", "node_type", "status", "attempts", "error", "started_at", "finished_at")
                 if k in n}
                for n in failed
            ],
            "nodes": [{k: n.get(k) for k in ("node_id", "node_type", "status", "attempts") if k in n} for n in items],
            "nodes_ok": nodes.get("ok", False),
        }
        return emit({"ok": True, "data": out})

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
