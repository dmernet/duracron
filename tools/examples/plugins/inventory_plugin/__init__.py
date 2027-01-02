"""Inventory Plugin — DuraCron example Python plugin.

A plugin is a trusted in-process Python package installed from a ZIP archive.
The Engine never scans arbitrary modules: ``manifest.json`` is the single source
of truth describing which methods exist and where their entrypoints live.

Method entrypoints receive ``(context, inputs)``:

* ``context`` is a controlled host API (``app.methods.base.MethodContext``):
  identity metadata, structured logging, cooperative cancellation and the
  execution-scoped idempotency key.  It never exposes database connections.
* ``inputs`` is the resolved Method input object, already validated against the
  manifest ``input_schema``.

Return a JSON-serializable value (validated against ``output_schema``) or raise
``MethodBusinessError`` (business rejection, never retried) /
``MethodExecutionError`` (execution failure, retryable by policy).
"""
from __future__ import annotations

from typing import Any

from app.core.logging import get_logger

logger = get_logger("plugin.inventory")

__all__ = ["on_load"]


def on_load(host: Any) -> None:
    """Optional hook called once after the package is imported."""
    host.log("inventory plugin loaded")
