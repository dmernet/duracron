"""inventory.query@1.0.0 — read-only stock lookup (no side effect)."""
from __future__ import annotations

from typing import Any

from app.methods.base import MethodBusinessError

from ._store import STOCK


def execute(context: Any, inputs: dict) -> dict:
    """Return the current quantity for one SKU.

    Raises ``MethodBusinessError`` when the SKU is unknown: business rejections
    are never retried automatically, regardless of retry policy.
    """
    sku = str(inputs["sku"])
    context.log("inventory.query", sku=sku)
    if sku not in STOCK:
        raise MethodBusinessError(
            code="INVENTORY_SKU_NOT_FOUND",
            message=f"unknown sku: {sku}",
            details=[{"sku": sku, "known_skus": sorted(STOCK.keys())}],
        )
    quantity = STOCK[sku]
    return {"sku": sku, "quantity": quantity, "available": quantity > 0}
