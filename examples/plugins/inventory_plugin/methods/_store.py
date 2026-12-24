"""Process-local demo stock table shared by the example methods.

A real plugin would talk to an external system or a controlled gateway; this
in-memory table only exists so the example is self-contained.
"""
from __future__ import annotations

from typing import Dict

# sku -> on-hand quantity
STOCK: Dict[str, int] = {
    "SKU-001": 42,
    "SKU-002": 0,
    "SKU-003": 7,
}

# idempotency key -> cached result of inventory.update (client_key idempotency)
APPLIED: Dict[str, dict] = {}
