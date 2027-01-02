"""__PLUGIN_ID__.request — reusable REST connector method (standard library only).

Only http/https URLs are accepted. Secrets (API keys) belong in engine Secrets:
read them with context.get_secret("name") instead of copying them into task inputs.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any


def execute(context: Any, inputs: dict) -> dict:
    url = str(inputs["url"])
    if not url.startswith(("http://", "https://")):
        raise ValueError("url must start with http:// or https://")
    method = str(inputs.get("method") or "GET").upper()
    timeout = float(inputs.get("timeout") or 15)
    headers = {str(k): str(v) for k, v in (inputs.get("headers") or {}).items()}
    body = inputs.get("body")
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    started = time.time()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
            resp_headers = dict(resp.getheaders())
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
        resp_headers = dict(exc.headers.items()) if exc.headers else {}
    elapsed_ms = round((time.time() - started) * 1000)
    text = raw.decode("utf-8", errors="replace")
    try:
        parsed: Any = json.loads(text) if text else None
    except ValueError:
        parsed = text[:8000]
    context.log("__PLUGIN_ID__.request", url=url, method=method, status=status, elapsed_ms=elapsed_ms)
    return {"ok": 200 <= status < 300, "status": status, "body": parsed, "headers": resp_headers}
