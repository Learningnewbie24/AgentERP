"""Deterministic replenishment calculation helpers (never delegated to an LLM)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any


def calculate_replenishment_proposal(
    *,
    low_stock_product: dict[str, Any],
    vendor_options: list[dict[str, Any]],
    open_purchase_lines: list[dict[str, Any]] | None = None,
    company_id: int = 1,
    currency_id: int = 1,
) -> dict[str, Any]:
    """Compute a deterministic draft purchase-order proposal from verified ERP records."""
    product_id = low_stock_product.get("id")
    if not isinstance(product_id, int) or product_id <= 0:
        raise ValueError("low_stock_product.id must be a positive integer.")

    forecast_qty = Decimal(str(low_stock_product.get("qty_forecast", 0)))
    max_qty = Decimal(str(low_stock_product.get("reordering_max_qty", 0)))
    min_qty = Decimal(str(low_stock_product.get("reordering_min_qty", 0)))
    target_qty = max_qty if max_qty > 0 else min_qty

    pending_qty = Decimal("0")
    for line in open_purchase_lines or []:
        if line.get("product_id") and (
            line["product_id"] == product_id
            or (isinstance(line["product_id"], list) and line["product_id"][0] == product_id)
        ):
            ordered = Decimal(str(line.get("product_qty", 0)))
            received = Decimal(str(line.get("qty_received", 0)))
            if ordered > received:
                pending_qty += ordered - received

    shortage = target_qty - forecast_qty - pending_qty
    if shortage <= 0:
        return {"needs_order": False, "product_id": product_id, "shortage": "0", "pending_qty": str(pending_qty)}

    if not vendor_options:
        raise ValueError(f"No verified vendor options available for product {product_id}.")

    # Pick lowest unit price vendor (ties broken by shortest delay).
    best = min(
        vendor_options,
        key=lambda v: (Decimal(str(v.get("price", "0"))), int(v.get("delay", 9999))),
    )
    partner = best.get("partner_id")
    vendor_id = partner[0] if isinstance(partner, list) and partner else partner
    if not isinstance(vendor_id, int) or vendor_id <= 0:
        raise ValueError("Selected vendor record lacks a valid integer partner ID.")

    uom = best.get("uom_id") or low_stock_product.get("uom")
    uom_id = uom[0] if isinstance(uom, list) and uom else uom
    if not isinstance(uom_id, int) or uom_id <= 0:
        raise ValueError("Selected product/vendor record lacks a valid integer UoM ID.")

    min_order_qty = Decimal(str(best.get("min_qty", 0)))
    order_qty = max(shortage, min_order_qty)
    unit_price = Decimal(str(best.get("price", 0)))
    if unit_price <= 0:
        raise ValueError("Selected vendor option must have a positive unit price.")

    currency = best.get("currency_id")
    resolved_currency_id = currency[0] if isinstance(currency, list) and currency else (currency or currency_id)

    result: dict[str, Any] = {
        "needs_order": True,
        "product_id": product_id,
        "shortage": format(shortage, "f"),
        "pending_qty": format(pending_qty, "f"),
        "estimated_total": format(order_qty * unit_price, "f"),
        "tool_name": "create_draft_purchase_order",
        "arguments": {
            "vendor_id": vendor_id,
            "company_id": company_id,
            "currency_id": int(resolved_currency_id),
            "lines": [
                {
                    "product_id": product_id,
                    "uom_id": uom_id,
                    "quantity": format(order_qty, "f"),
                    "unit_price": format(unit_price, "f"),
                }
            ],
        },
    }
    if min_qty > 0:
        result["preconditions"] = {"expected_min_qty": format(min_qty, "f")}
    return result
