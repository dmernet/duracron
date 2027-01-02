"""inventory.update@1.0.0 — stock adjustment with client_key idempotency."""
from __future__ import annotations

from typing import Any

from app.methods.base import MethodBusinessError

from ._store import APPLIED, STOCK


def execute(context: Any, inputs: dict) -> dict:
    """Apply a signed stock delta exactly once per client idempotency key.

    The manifest declares ``side_effect=true`` and ``idempotency=client_key``:
    the Engine only retries this method when the Run carries an Idempotency-Key
    (exposed here as ``context.idempotency_key``).  When the same key is seen
    again after a retry, the previously applied result is returned unchanged so
    the adjustment is not applied twice.
    """
    sku = str(inputs["sku"])
    delta = int(inputs["delta"])
    idem_key = context.idempotency_key or ""

    if idem_key and idem_key in APPLIED:
        context.log("inventory.update deduplicated", sku=sku, key=idem_key)
        return dict(APPLIED[idem_key])

    if sku not in STOCK:
        raise MethodBusinessError(
            code="INVENTORY_SKU_NOT_FOUND",
            message=f"unknown sku: {sku}",
            details=[{"sku": sku}],
        )
    previous = STOCK[sku]
    new_quantity = previous + delta
    if new_quantity < 0:
        raise MethodBusinessError(
            code="INVENTORY_INSUFFICIENT_STOCK",
            message=f"adjustment {delta} would make stock negative (current {previous})",
            details=[{"sku": sku, "current": previous, "delta": delta}],
        )
    STOCK[sku] = new_quantity
    result = {"sku": sku, "quantity": new_quantity, "previous": previous, "applied": True}
    if idem_key:
        APPLIED[idem_key] = dict(result)
    context.log("inventory.update applied", sku=sku, delta=delta, quantity=new_quantity)
    return result
