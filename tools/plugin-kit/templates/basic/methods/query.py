"""__METHOD_ID__ — basic read-only method template."""
from __future__ import annotations

from typing import Any


def execute(context: Any, inputs: dict) -> dict:
    """Return a JSON-serializable dict matching the manifest output_schema."""
    context.log("__METHOD_ID__", query=inputs.get("query"))
    return {"result": str(inputs.get("query", "")).strip()}
