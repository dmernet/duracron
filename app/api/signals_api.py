"""Signal delivery endpoint (document 14)."""
from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.common import ok, read_json_object, require_admin
from app.api.middleware import get_actor, get_request_id
from app.core.errors import INVALID_REQUEST, PAYLOAD_TOO_LARGE, SIGNAL_INVALID, EngineError
from app.core.utils import canonical_json, compact_json_bytes, sha256_bytes

router = APIRouter(dependencies=[Depends(require_admin)])

_SIGNAL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


@router.post("/runs/{run_id}/signals", tags=["runs"])
async def deliver_signal(run_id: str, request: Request) -> Any:
    engine = _engine(request)
    body = await read_json_object(request, error_code=INVALID_REQUEST)
    allowed = {"signal_name", "payload", "signal_id"}
    unknown = sorted(set(body.keys()) - allowed)
    if unknown:
        raise EngineError(INVALID_REQUEST, f"Unknown field(s): {', '.join(unknown)}", details=[])
    signal_name = body.get("signal_name")
    if not isinstance(signal_name, str) or not _SIGNAL_NAME_RE.match(signal_name):
        raise EngineError(SIGNAL_INVALID, "signal_name is invalid", details=[{"field": "signal_name"}])
    signal_id = body.get("signal_id")
    if signal_id is None:
        signal_id = uuid.uuid4().hex
    elif not isinstance(signal_id, str) or not _SIGNAL_NAME_RE.match(signal_id):
        raise EngineError(SIGNAL_INVALID, "signal_id is invalid", details=[{"field": "signal_id"}])
    payload = body.get("payload", {})
    if not isinstance(payload, dict):
        raise EngineError(SIGNAL_INVALID, "payload must be an object", details=[{"field": "payload"}])
    try:
        if compact_json_bytes(payload) > int(engine.settings.max_inline_output_bytes):
            raise EngineError(PAYLOAD_TOO_LARGE, "Signal payload exceeds the inline budget",
                              details=[{"limit": engine.settings.max_inline_output_bytes}])
        payload_hash = "sha256:" + sha256_bytes(canonical_json(payload).encode("utf-8"))
    except EngineError:
        raise
    except (TypeError, ValueError):
        raise EngineError(SIGNAL_INVALID, "payload is not JSON-serializable", details=[{"field": "payload"}])
    result = await _call(engine.backend.deliver_signal, run_id, signal_name, signal_id, payload, payload_hash,
                         get_actor(request), get_request_id(request))
    return ok(result)
