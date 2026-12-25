"""HTTP representation checks shared by task and route response paths."""

import base64
import hashlib
import json
import os
import re
import time
from urllib.parse import quote, unquote, urlsplit

from sqlalchemy import text
from starlette.responses import Response, StreamingResponse
from starlette.background import BackgroundTask

from app.core.errors import EngineError

FIELDS = {
    "stream_options",
    "body_mode",
    "headers",
    "body",
    "status_code",
    "filename",
    "encoding",
    "disposition",
    "location",
}
TYPES = {
    "json": "application/json",
    "text": "text/plain; charset=utf-8",
    "binary": "application/octet-stream",
    "artifact": "",
    "empty": "",
    "redirect": "",
}
EXTRA = {"artifact": {"filename", "disposition"}, "binary": {"encoding"}, "redirect": {"location"}}
BLOCKED = {
    "set-cookie",
    "upgrade",
    "keep-alive",
    "te",
    "trailer",
    "proxy-authenticate",
    "proxy-authorization",
    "content-encoding",
    "proxy-connection",
    "x-accel-redirect",
    "x-sendfile",
    "refresh",
}
FRAMING = {"content-length", "transfer-encoding", "connection"}


def require(ok, message, code="RESPONSE_VALUE_INVALID"):
    if not ok:
        raise EngineError(code, message)


def check_config(cfg, default=False, stream_limits=None):
    mode = cfg.get("body_mode", "json")
    if mode in ("stream", "sse"):
        from app.streams import options

        require(
            not default
            and set(cfg) <= {"body_mode", "headers", "status_code", "stream_options"}
            and cfg.get("status_code", 200) == 200,
            "Invalid live configuration",
        )
        from app.core.config import STREAM_DEFAULTS
        options(mode, cfg.get("stream_options", {}), stream_limits or STREAM_DEFAULTS)
        return
    require(isinstance(mode, str) and mode in TYPES, "Unsupported body_mode")
    require(not default or mode != "artifact", "Artifact needs a Run")
    allowed = {"body_mode", "status_code", "headers", "body"} | EXTRA.get(mode, set())
    require(not set(cfg).difference(allowed), "Incompatible response fields")
    if mode in ("text", "artifact", "binary"):
        require("body" in cfg, "Missing body")
    if mode == "binary":
        require(cfg.get("encoding") == "base64", "Expected base64 encoding")
    if mode == "redirect":
        require("location" in cfg and "body" not in cfg, "Expected location only")
    if mode == "artifact":
        require(cfg.get("disposition", "attachment") in ("inline", "attachment"), "Invalid disposition")
    if default:

        def static(v):
            if isinstance(v, dict):
                return not set(v).intersection(("$request", "$ref", "$secret", "$artifact")) and all(
                    map(static, v.values())
                )
            return not isinstance(v, list) or all(map(static, v))

        require(static(cfg), "Route defaults must be static")


def destination(value, settings):
    ok = "REDIRECT_TARGET_DENIED"
    require(
        isinstance(value, str)
        and value.isascii()
        and not re.search(r"[\x00-\x20\x7f\\]|%(?![a-fA-F0-9]{2})", value),
        "Invalid location",
        ok,
    )
    decoded = unquote(value)
    require(
        not re.search(r"[\x00-\x1f\x7f\\]", decoded) and not decoded.startswith("//"), "Unsafe location", ok
    )
    if value.startswith("/"):
        return
    try:
        url = urlsplit(value)
        origins = json.loads(settings.redirect_origins_json)
        valid = (
            url.scheme == "https"
            and url.hostname
            and url.username is None
            and isinstance(origins, list)
            and f"https://{url.netloc.lower()}" in origins
        )
        _ = url.port
    except (ValueError, TypeError):
        valid = False
    require(valid, "Origin not allowed", ok)


def prepare(cfg, settings, conn=None, run_id=None):
    check_config(cfg, stream_limits=settings.stream_limits)
    mode = cfg.get("body_mode", "json")
    status = cfg.get("status_code", {"redirect": 303, "empty": 204}.get(mode, 200))
    require(type(status) is int and 100 <= status <= 599, "Invalid HTTP status")
    if "body_mode" in cfg:
        require(
            status >= 200 and status != 206 and (mode == "empty" or status not in (204, 205, 304)),
            "Invalid mode/status",
        )
    headers, names, meta = {}, set(), {}
    raw = cfg.get("headers", {})
    require(isinstance(raw, dict), "Invalid headers")
    for k, v in raw.items():
        key = k.lower()
        if key in FRAMING and "body_mode" not in cfg:
            continue
        require(
            key not in names | BLOCKED | FRAMING
            and not key.startswith("x-duracron-")
            and re.fullmatch(r"[a-z0-9!#$%&'*+.^_`|~-]+", key),
            "Invalid header name",
        )
        names.add(key)
        v = str(v)
        require(re.fullmatch(r"[ -~]*", v), "Invalid header value")
        if key == "location":
            require(mode != "redirect", "Duplicate location")
            destination(v, settings)
        headers[k] = v
    body = cfg.get("body", {} if mode == "json" else None)
    if mode == "text":
        require(isinstance(body, str), "Expected text")
        require(
            len(body.encode()) <= settings.response_text_max_bytes,
            "Text limit exceeded",
            "RESPONSE_TOO_LARGE",
        )
    elif mode == "binary":
        try:
            data = base64.b64decode(body, validate=True)
        except (ValueError, TypeError):
            raise EngineError("RESPONSE_VALUE_INVALID", "Malformed Base64")
        require(base64.b64encode(data).decode() == body, "Invalid binary")
        require(
            len(data) <= settings.response_binary_max_bytes, "Binary limit exceeded", "RESPONSE_TOO_LARGE"
        )
    elif mode == "redirect":
        require(status in (301, 302, 303, 307, 308), "Invalid redirect status")
        destination(cfg["location"], settings)
        headers["Location"] = cfg["location"]
    elif mode == "empty":
        require(body is None, "Empty response cannot have a body")
    elif mode == "artifact":
        require(
            conn is not None and isinstance(body, str) and re.fullmatch("art_[0-9a-f]{32}", body),
            "Invalid artifact",
        )
        row = (
            conn.execute(
                text("SELECT * FROM artifacts WHERE artifact_id=:a AND run_id=:r AND expires_at>:t"),
                {"a": body, "r": run_id, "t": time.time()},
            )
            .mappings()
            .first()
        )
        require(row, "Unavailable artifact", "RESPONSE_ARTIFACT_FORBIDDEN")
        require(
            "content-type" not in names and "content-disposition" not in names, "Artifact headers are managed"
        )
        filename = cfg.get("filename", row["name"])
        require(isinstance(filename, str) and not re.search(r"[\x00-\x1f\x7f]", filename), "Invalid filename")
        filename = re.split(r"[/\\]", filename)[-1] or "download"
        fallback = re.sub("[^A-Za-z0-9_.-]", "_", filename)
        mime = row["content_type"]
        require(re.fullmatch("[ -~]+", mime), "Invalid artifact media type")
        disp = (
            cfg.get("disposition", "attachment")
            if mime in ("image/png", "image/jpeg", "image/gif", "image/webp", "text/plain")
            else "attachment"
        )
        headers["Content-Type"] = mime
        headers["Content-Disposition"] = (
            f"""{disp}; filename="{fallback}"; filename*=UTF-8''{quote(filename, safe="")}"""
        )
        meta = {k: row[k] for k in ("size_bytes", "sha256", "content_type")}
        meta.update(filename=filename, disposition=disp)
    if mode in ("sse", "stream"):
        if mode == "sse":
            require("content-type" not in names, "SSE controls content type")
        if "content-type" not in names:
            headers["Content-Type"] = (
                "text/event-stream; charset=utf-8" if mode == "sse" else "application/octet-stream"
            )
        meta["options"] = cfg.get("stream_options", {})
        require(
            not names.intersection({"cache-control", "x-accel-buffering", "location"}),
            "Reserved transport headers",
        )
    elif TYPES[mode] and "content-type" not in names:
        headers["Content-Type"] = TYPES[mode]
    mime = next((v.lower() for k, v in headers.items() if k.lower() == "content-type"), "")
    if mode == "text":
        require("charset=" not in mime or mime.endswith("charset=utf-8"), "Expected UTF-8")
    if any(t in mime for t in ("html", "xml", "javascript")):
        require(
            settings.public_base_url and mode == "text" or mode in ("binary", "artifact"),
            "Dedicated public origin required",
        )
        headers = {
            k: v
            for k, v in headers.items()
            if k.lower()
            not in (
                "content-security-policy",
                "cache-control",
                "referrer-policy",
                "x-content-type-options",
                "content-disposition",
            )
        }
        from app.assets import origin

        asset = " " + origin(settings.asset_base_url) if settings.asset_base_url else ""
        headers.update(
            {
                "Content-Security-Policy": f"default-src 'none'; style-src 'self' 'unsafe-inline'{asset}; img-src 'self' data:{asset}; font-src 'self'{asset}; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            }
        )
        if mode != "text":
            headers["Content-Disposition"] = "attachment"
    require(sum(len(k) + len(v) + 4 for k, v in headers.items()) <= 16384, "Response headers too large")
    result = dict(status_code=status, headers=headers, body=body)
    if "body_mode" in cfg:
        result.update(body_mode=mode, meta=meta)
    return result


def deliver(request, desc):
    engine = request.app.state.engine
    mode, status = desc.get("body_mode", "json"), desc["status_code"]
    body, headers = desc["body"], dict(desc["headers"])
    for k, v in headers.items():
        if k.lower() == "location":
            try:
                destination(v, engine.settings)
            except EngineError:
                return Response("REDIRECT_TARGET_DENIED", 403)
    headers = {k: v for k, v in headers.items() if k.lower() not in FRAMING}
    if mode == "artifact":
        try:
            data = engine.artifact_service.get_meta(body)
            f = open(os.path.join(engine.settings.artifacts_dir, body), "rb")
        except (EngineError, OSError):
            return Response("ARTIFACT_UNAVAILABLE", 410)
        if (
            data["sha256"] != desc["meta"]["sha256"]
            or hashlib.file_digest(f, "sha256").hexdigest() != data["sha256"]
        ):
            f.close()
            return Response("ARTIFACT_UNAVAILABLE", 410)
        f.seek(0)
        headers["Content-Length"] = str(data["size_bytes"])
        if request.method == "HEAD":
            f.close()
            return Response(b"", status, headers)
        return StreamingResponse(
            iter(lambda: f.read(65536), b""), status, headers, background=BackgroundTask(f.close)
        )
    if mode == "json":
        payload = json.dumps(body, ensure_ascii=False).encode()
    elif mode == "binary":
        payload = base64.b64decode(body)
    elif mode == "text":
        payload = body.encode()
    else:
        payload = b""
    if status in (204, 205, 304) or status < 200:
        payload = b""
    if request.method == "HEAD":
        headers["Content-Length"] = str(len(payload))
        payload = b""
    return Response(payload, status, headers)


def validate_literals(raw, settings):
    def dynamic(value):
        if isinstance(value, dict):
            return "$ref" in value or any(map(dynamic, value.values()))
        if isinstance(value, list):
            return any(map(dynamic, value))
        return isinstance(value, str) and "${" in value

    errors = []
    for n in raw.get("nodes", []):
        if n.get("node_type") != "response":
            continue
        cfg = n.get("config", {})
        if "body_mode" not in cfg or cfg["body_mode"] == "artifact" or dynamic(cfg):
            continue
        try:
            prepare(cfg, settings)
        except EngineError as exc:
            errors.append(
                dict(
                    node_id=n["node_id"], field="config", code="RESPONSE_CONFIG_INVALID", message=exc.message
                )
            )
    return errors
