"""__PLUGIN_ID__.get — read one item (no side effect)."""
from __future__ import annotations

from typing import Any

from ._store import ITEMS


def execute(context: Any, inputs: dict) -> dict:
    key = str(inputs["key"])
    value = ITEMS.get(key)
    context.log("__PLUGIN_ID__.get", key=key, found=value is not None)
    return {"key": key, "value": value, "found": value is not None}
