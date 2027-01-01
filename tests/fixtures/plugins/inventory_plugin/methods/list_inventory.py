"""inventory.list@1.0.0 — read-only stock overview across all SKUs."""
from __future__ import annotations

from typing import Any

from ._store import STOCK


def execute(context: Any, inputs: dict) -> dict:
    """Return every SKU, optionally narrowed to low-stock items."""
    low_stock_only = bool(inputs.get("low_stock_only", False))
    threshold = int(inputs.get("threshold", 5))
    all_items = [
        {"sku": sku, "quantity": quantity, "available": quantity > 0}
        for sku, quantity in sorted(STOCK.items())
    ]
    low_stock = [item for item in all_items if item["quantity"] <= threshold]
    items = low_stock if low_stock_only else all_items
    result = {
        "items": items,
        "total": len(items),
        "available_count": sum(1 for item in items if item["available"]),
        "out_of_stock_count": sum(1 for item in items if item["quantity"] == 0),
        "low_stock_count": len(low_stock),
        "threshold": threshold,
    }
    context.log(
        "inventory.list",
        total=result["total"],
        low_stock=result["low_stock_count"],
        threshold=threshold,
    )
    return result
