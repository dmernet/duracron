"""Explicit v1.1 HTTP request representations and bounded transfer."""

import asyncio
import base64
import json
import time
from contextlib import ExitStack
from urllib.parse import urlencode

import httpx

from app.methods.base import MethodBusinessError, MethodExecutionError, MethodTimeoutError
from app.core.errors import EngineError
from .http_request import HttpRequestMethod


def ensure(ok):
    if not ok:
        raise MethodBusinessError("METHOD_INPUT_INVALID", "Invalid outbound request")


def clean(v):
    ensure(isinstance(v, str) and not any(ord(c) < 32 or ord(c) == 127 for c in v))
    return v


def origin(url):
    ensure(url.scheme in ("https", "http") and not url.userinfo and url.host)
    return url.scheme, url.host, url.port


class Outbound(HttpRequestMethod):
    version = "1.1.0"
    input_schema = dict(
        HttpRequestMethod.input_schema,
        additionalProperties=False,
        properties={
            **HttpRequestMethod.input_schema["properties"],
            "body_mode": {
                "type": "string",
                "enum": ["none", "json", "text", "form", "multipart", "artifact"],
            },
            "response_mode": {"type": "string", "enum": ["auto", "json", "text", "base64", "artifact"]},
            "status_policy": {"type": "string", "enum": ["return", "require_2xx"]},
            "retry_statuses": {"type": "array"},
            "redirects": {"type": "string", "enum": ["none", "same_origin"]},
        },
    )

    def __init__(self, settings, timeout):
        super().__init__(timeout)
        self.settings = settings

    async def execute(self, context, inputs):
        try:
            with ExitStack() as stack:
                return await self.request(stack, context, inputs)
        except httpx.TimeoutException as exc:
            raise MethodTimeoutError("HTTP timeout") from exc
        except httpx.HTTPError as exc:
            raise MethodExecutionError("HTTP_REQUEST_FAILED", "HTTP transfer failed") from exc
        except EngineError as exc:
            raise MethodBusinessError(exc.code, exc.message) from exc
        except (KeyError, ValueError, TypeError, AttributeError, httpx.InvalidURL) as exc:
            raise MethodBusinessError("METHOD_INPUT_INVALID", "Invalid HTTP parameters") from exc

    async def request(self, stack, ctx, d):
        start = time.monotonic()
        url = httpx.URL(d["url"])
        target = origin(url)
        method = d.get("method", "GET")
        policy = d.get("status_policy", "return")
        retry = d.get("retry_statuses", [])
        ensure(
            not retry
            or policy == "require_2xx"
            and all(type(v) is int and (v in (408, 429) or 500 <= v < 600) for v in retry)
        )
        headers = {k.lower(): clean(v) for k, v in d.get("headers", {}).items()}
        ensure(
            len(headers) == len(d.get("headers", {}))
            and not headers.keys() & {"content-length", "transfer-encoding", "host"}
        )
        if key := d.get("idempotency_key") or ctx.idempotency_key:
            headers.setdefault("idempotency-key", clean(key))
        mode = d.get("body_mode", "json" if "body" in d else "none")
        body = d.get("body")
        ensure((mode == "none") == ("body" not in d))
        args = {"params": d.get("params")}
        if mode in ("text", "form", "json"):
            if mode == "form":
                ensure(
                    isinstance(body, list)
                    and all(
                        isinstance(p, list) and len(p) == 2 and all(isinstance(v, str) for v in p)
                        for p in body
                    )
                )
                raw, mime = urlencode(list(map(tuple, body))), "application/x-www-form-urlencoded"
            elif mode == "json":
                raw, mime = json.dumps(body, allow_nan=False, ensure_ascii=False), "application/json"
            else:
                ensure(isinstance(body, str))
                raw, mime = body, "text/plain"
            ensure(headers.setdefault("content-type", mime).split(";")[0].strip().lower() == mime)
            args["content"] = raw.encode()
        elif mode == "multipart":
            ensure("content-type" not in headers and isinstance(body, list) and 0 < len(body) <= 100)
            files = args["files"] = []
            for p in body:
                name = clean(p["name"])
                if "text" in p:
                    ensure(set(p) == {"name", "text"} and isinstance(p["text"], str))
                    files.append((name, (None, p["text"])))
                else:
                    ensure(set(p) <= {"name", "artifact_id", "filename", "content_type"})
                    filename = clean(p.get("filename", "file"))
                    ensure("/" not in filename and "\\" not in filename)
                    f = stack.enter_context(ctx.open_artifact_reader(p["artifact_id"]))
                    files.append(
                        (name, (filename, f, clean(p.get("content_type", "application/octet-stream"))))
                    )
        elif mode == "artifact":
            f = stack.enter_context(ctx.open_artifact_reader(body))
            headers["content-length"] = str(f.seek(0, 2))
            f.seek(0)

            async def chunks():
                while data := await asyncio.to_thread(f.read, 65536):
                    ctx.raise_if_cancelled()
                    yield data

            args["content"] = chunks()
        limit = self.settings.artifact_max_bytes
        async with httpx.AsyncClient(
            timeout=d.get("timeout_seconds", self.timeout), follow_redirects=False
        ) as client:
            for hop in range(6):
                req = client.build_request(method, url, headers=headers, **args)
                ensure(int(req.headers.get("content-length", 0)) <= limit)
                resp = await client.send(req, stream=True)
                try:
                    if resp.has_redirect_location and d.get("redirects") == "same_origin":
                        ensure(method in ("GET", "HEAD") and hop < 5 and mode == "none")
                        url = resp.url.join(resp.headers["location"])
                        ensure(origin(url) == target)
                        args = {}
                        continue
                    status = resp.status_code
                    if policy == "require_2xx" and not resp.is_success:
                        cls = MethodExecutionError if status in retry else MethodBusinessError
                        raise cls("HTTP_STATUS_REJECTED", f"HTTP {status}")
                    value = await self.consume(resp, d.get("response_mode", "auto"), ctx)
                    return dict(
                        status_code=status,
                        headers=dict(resp.headers),
                        body=value,
                        elapsed_ms=(time.monotonic() - start) * 1000,
                        url=str(resp.url),
                    )
                finally:
                    await resp.aclose()

    async def consume(self, resp, mode, ctx):
        mime = resp.headers.get("content-type", "application/octet-stream")
        ensure(mode != "artifact" or ctx.stage_artifact is not None)
        stage = ctx.stage_artifact("download", mime) if mode == "artifact" else None
        buf = bytearray()
        try:
            async for part in resp.aiter_bytes(65536):
                ctx.raise_if_cancelled()
                if stage:
                    await asyncio.to_thread(stage.write, part)
                else:
                    if len(buf) + len(part) > min(
                        self.settings.max_inline_output_bytes, self.settings.artifact_max_bytes
                    ):
                        raise MethodBusinessError("NODE_OUTPUT_TOO_LARGE", "Inline response too large")
                    buf.extend(part)
            if stage:
                return await asyncio.to_thread(stage.finish)
            if mode == "base64":
                return base64.b64encode(buf).decode()
            if mode == "json" or mode == "auto" and "json" in mime.lower():
                try:
                    return json.loads(buf)
                except ValueError:
                    if mode == "json":
                        raise MethodBusinessError("HTTP_RESPONSE_INVALID", "Invalid JSON")
            return buf.decode(errors="strict" if mode == "text" else "replace")
        except UnicodeError as exc:
            raise MethodBusinessError("HTTP_RESPONSE_INVALID", "Invalid UTF-8") from exc
        finally:
            if stage:
                stage.abort()
