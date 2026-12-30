"""Explicit draft purchase-order creation and verification adapter."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from agent_erp.security.approval_context import canonical_action_hash

from .client import OdooAPIError, OdooClient


def _positive_decimal(value: Any, field_name: str) -> str:
    if isinstance(value, bool):
        raise OdooAPIError(f"{field_name} must be a positive decimal.")
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise OdooAPIError(f"{field_name} must be a positive decimal.") from None
    if not decimal.is_finite() or decimal <= 0:
        raise OdooAPIError(f"{field_name} must be a positive decimal.")
    return format(decimal, "f")


def validate_draft_purchase_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    vendor_id = arguments.get("vendor_id")
    company_id = arguments.get("company_id")
    currency_id = arguments.get("currency_id")
    lines = arguments.get("lines")

    for name, value in (
        ("vendor_id", vendor_id),
        ("company_id", company_id),
        ("currency_id", currency_id),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise OdooAPIError(f"{name} must be a positive integer.")
    if not isinstance(lines, list) or not lines or len(lines) > 50:
        raise OdooAPIError("lines must contain between 1 and 50 items.")

    normalized_lines = []
    for line in lines:
        if not isinstance(line, dict):
            raise OdooAPIError("Each purchase line must be an object.")
        product_id = line.get("product_id")
        uom_id = line.get("uom_id")
        if isinstance(product_id, bool) or not isinstance(product_id, int) or product_id <= 0:
            raise OdooAPIError("line.product_id must be a positive integer.")
        if isinstance(uom_id, bool) or not isinstance(uom_id, int) or uom_id <= 0:
            raise OdooAPIError("line.uom_id must be a positive integer.")
        normalized_lines.append(
            {
                "product_id": product_id,
                "uom_id": uom_id,
                "quantity": _positive_decimal(line.get("quantity"), "line.quantity"),
                "unit_price": _positive_decimal(line.get("unit_price"), "line.unit_price"),
            }
        )

    result = {
        "vendor_id": vendor_id,
        "company_id": company_id,
        "currency_id": currency_id,
        "lines": normalized_lines,
    }
    if "date_planned" in arguments:
        date_planned = arguments["date_planned"]
        if not isinstance(date_planned, str) or not date_planned:
            raise OdooAPIError("date_planned must be a non-empty ISO string.")
        result["date_planned"] = date_planned
    if "warehouse_id" in arguments:
        warehouse_id = arguments["warehouse_id"]
        if isinstance(warehouse_id, bool) or not isinstance(warehouse_id, int) or warehouse_id <= 0:
            raise OdooAPIError("warehouse_id must be a positive integer.")
        result["warehouse_id"] = warehouse_id
    return result


def create_draft_purchase_order(
    client: OdooClient,
    *,
    operation_key: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    normalized = validate_draft_purchase_arguments(arguments)
    action_hash = canonical_action_hash(normalized)

    existing = client.call(
        "purchase.order",
        "search_read",
        {
            "domain": [["x_agent_erp_operation_key", "=", operation_key]],
            "fields": [
                "id",
                "name",
                "partner_id",
                "company_id",
                "currency_id",
                "state",
                "order_line",
                "x_agent_erp_action_hash",
            ],
            "limit": 2,
            "offset": 0,
        },
    )
    if not isinstance(existing, list) or any(not isinstance(row, dict) for row in existing):
        raise OdooAPIError("Odoo returned malformed purchase-order idempotency records.")
    if len(existing) > 1:
        raise OdooAPIError("Odoo returned multiple purchase orders for one operation key.")
    if existing:
        if existing[0].get("x_agent_erp_action_hash") not in ("", None, action_hash):
            raise OdooAPIError("The existing purchase order uses a different approved action hash.")
        return {
            "status": "existing",
            "operation_key": operation_key,
            "order": existing[0],
        }

    line_commands = []
    for line in normalized["lines"]:
        vals = {
            "product_id": line["product_id"],
            "product_qty": float(line["quantity"]),
            "price_unit": float(line["unit_price"]),
            "uom_id": line["uom_id"],
        }
        if "date_planned" in normalized:
            vals["date_planned"] = normalized["date_planned"]
        line_commands.append((0, 0, vals))

    vals = {
        "partner_id": normalized["vendor_id"],
        "company_id": normalized["company_id"],
        "currency_id": normalized["currency_id"],
        "state": "draft",
        "order_line": line_commands,
        "x_agent_erp_operation_key": operation_key,
        "x_agent_erp_action_hash": action_hash,
    }
    created = client.call("purchase.order", "create", {"vals_list": [vals]})
    if not isinstance(created, list) or len(created) != 1 or not isinstance(created[0], int):
        raise OdooAPIError("Odoo did not return the expected purchase-order ID.")
    order_id = created[0]

    verified = client.call(
        "purchase.order",
        "read",
        {
            "ids": [order_id],
            "fields": [
                "id",
                "name",
                "partner_id",
                "company_id",
                "currency_id",
                "state",
                "order_line",
            ],
        },
    )
    if not isinstance(verified, list) or len(verified) != 1 or not isinstance(verified[0], dict):
        raise OdooAPIError("Odoo did not verify the created purchase order.")
    if verified[0].get("state") != "draft":
        raise OdooAPIError("Odoo created a purchase order outside draft state.")

    return {
        "status": "created",
        "operation_key": operation_key,
        "order": verified[0],
    }
