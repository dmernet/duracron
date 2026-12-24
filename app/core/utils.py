"""Small shared helpers: time, JSON, hashing, ids."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional


def now_ts() -> float:
    return time.time()


def ts_to_iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def iso_to_ts(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def json_dumps(value: Any) -> str:
    """Deterministic JSON serialisation (stable key order for hashing)."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def canonical_json(value: Any) -> str:
    """Canonical JSON (document 05 section 4.2): sorted keys, compact, no NaN/Infinity."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def canonical_json_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")


def compact_json(value: Any) -> str:
    """Compact UTF-8 JSON without sorting keys (inline budget measurement, document 07)."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def compact_json_bytes(value: Any) -> int:
    """UTF-8 byte length of compact JSON (inline budget measurement)."""
    return len(compact_json(value).encode("utf-8"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_dumps_pretty(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def json_loads(text: Optional[str], default: Any = None) -> Any:
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return default


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def definition_hash(definition: dict) -> str:
    """Stable content hash of a Task definition (semantic content only)."""
    return "sha256:" + sha256_hex(json_dumps(definition))


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex
    return f"{prefix}{raw}" if prefix else raw


def deep_copy(value: Any) -> Any:
    return json.loads(json.dumps(value)) if value is not None else None


TERMINAL_RUN_STATUSES = {"success", "failed", "cancelled", "interrupted"}
ACTIVE_RUN_STATUSES = {"pending", "running", "waiting", "cancelling"}
