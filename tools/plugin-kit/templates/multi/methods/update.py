"""__PLUGIN_ID__.set — write one item (side effect, client_key idempotency).

The engine passes the execution-scoped idempotency key on context; honouring it
makes retries safe: a repeated key returns the cached result instead of applying
the write twice.
"""
from __future__ import annotations

from typing import Any

from ._store import ITEMS

_APPLIED: dict[str, dict] = {}


def execute(context: Any, inputs: dict) -> dict:
    key = str(inputs["key"])
    value = str(inputs["value"])
    idem = getattr(context, "idempotency_key", "") or ""
    if idem and idem in _APPLIED:
        return _APPLIED[idem]
    ITEMS[key] = value
    result = {"key": key, "value": value, "applied": True}
    if idem:
        _APPLIED[idem] = result
    context.log("__PLUGIN_ID__.set", key=key)
    return result
