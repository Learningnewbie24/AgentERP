"""Explicit Odoo 20 read-only purchasing and replenishment tools.

Verified against live Odoo 20 (`purchase.order`, `purchase.order.line`, `product.supplierinfo`,
`stock.warehouse.orderpoint`, `product.product`). No runtime catalog file is required.
"""

from __future__ import annotations

from typing import Any

from agent_erp.integrations.odoo.client import OdooAPIError, OdooClient

PO_STATES = ("draft", "sent", "to approve", "purchase", "cancel")
PO_FIELDS = [
    "id",
    "name",
    "partner_id",
    "partner_ref",
    "state",
    "date_order",
    "date_planned",
    "amount_total",
    "currency_id",
    "company_id",
    "picking_type_id",
    "order_line",
]
PO_LINE_FIELDS = [
    "id",
    "order_id",
    "product_id",
    "product_qty",
    "qty_received",
    "qty_invoiced",
    "price_unit",
    "uom_id",
    "name",
    "state",
]


def _model(catalog: dict[str, Any] | None, model_name: str) -> dict[str, Any] | None:
    if catalog is None:
        return None
    model = catalog.get("models", {}).get(model_name)
    return model if isinstance(model, dict) else None


def _field_names(model: dict[str, Any]) -> set[str]:
    return {
        field["name"]
        for field in model.get("fields", [])
        if isinstance(field, dict) and isinstance(field.get("name"), str)
    }


def _bounded_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise OdooAPIError("limit must be an integer from 1 to 50.")
    return limit


def list_low_stock_products(
    client: OdooClient,
    catalog: dict[str, Any] | None = None,
    warehouse_id: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    limit = _bounded_limit(limit)
    required_rule_fields = {
        "product_id",
        "product_min_qty",
        "product_max_qty",
        "qty_forecast",
        "warehouse_id",
        "location_id",
    }
    if catalog is not None:
        orderpoint = _model(catalog, "stock.warehouse.orderpoint")
        product = _model(catalog, "product.product")
        if orderpoint is None:
            raise OdooAPIError(
                "stock.warehouse.orderpoint is unavailable; install stock reordering rules or grant metadata access."
            )
        if product is None:
            raise OdooAPIError("The product.product model is not visible to the connected Odoo identity.")
        missing = required_rule_fields - _field_names(orderpoint)
        if missing:
            raise OdooAPIError(
                "The stock.warehouse.orderpoint model does not expose required stock fields: "
                + ", ".join(sorted(missing))
            )

    if warehouse_id is not None and (isinstance(warehouse_id, bool) or warehouse_id <= 0):
        raise OdooAPIError("warehouse_id must be a positive integer.")

    rule_payload: dict[str, Any] = {
        "domain": [["active", "=", True]],
        "fields": sorted(required_rule_fields),
        "limit": limit,
        "offset": 0,
    }
    if warehouse_id is not None:
        rule_payload["domain"].append(["warehouse_id", "=", warehouse_id])

    rules = client.call("stock.warehouse.orderpoint", "search_read", rule_payload)
    if not isinstance(rules, list) or any(not isinstance(row, dict) for row in rules):
        raise OdooAPIError("Odoo returned malformed stock reordering records.")

    low_rules = [
        rule
        for rule in rules
        if isinstance(rule.get("qty_forecast"), (int, float))
        and not isinstance(rule.get("qty_forecast"), bool)
        and isinstance(rule.get("product_min_qty"), (int, float))
        and not isinstance(rule.get("product_min_qty"), bool)
        and rule["qty_forecast"] < rule["product_min_qty"]
    ]

    product_ids = list(
        dict.fromkeys(
            rule["product_id"][0]
            for rule in low_rules
            if isinstance(rule.get("product_id"), list)
            and rule["product_id"]
            and isinstance(rule["product_id"][0], int)
        )
    )

    product_rows: dict[int, dict[str, Any]] = {}
    if product_ids:
        rows = client.call(
            "product.product",
            "read",
            {
                "ids": product_ids,
                "fields": [
                    "name",
                    "default_code",
                    "qty_available",
                    "incoming_qty",
                    "outgoing_qty",
                    "virtual_available",
                    "uom_id",
                ],
            },
        )
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise OdooAPIError("Odoo returned malformed product stock records.")
        product_rows = {row["id"]: row for row in rows if isinstance(row.get("id"), int)}

    products = []
    for rule in low_rules:
        product_link = rule.get("product_id")
        product_id = (
            product_link[0]
            if isinstance(product_link, list) and product_link and isinstance(product_link[0], int)
            else None
        )
        product_row = product_rows.get(product_id, {}) if product_id is not None else {}
        products.append(
            {
                "id": product_id,
                "name": product_row.get("name"),
                "default_code": product_row.get("default_code"),
                "qty_available": product_row.get("qty_available"),
                "incoming_qty": product_row.get("incoming_qty"),
                "outgoing_qty": product_row.get("outgoing_qty"),
                "virtual_available": product_row.get("virtual_available"),
                "qty_forecast": rule.get("qty_forecast"),
                "reordering_min_qty": rule.get("product_min_qty"),
                "reordering_max_qty": rule.get("product_max_qty"),
                "warehouse": rule.get("warehouse_id"),
                "location": rule.get("location_id"),
                "uom": product_row.get("uom_id"),
            }
        )

    return {
        "tool": "list_low_stock_products",
        "quantity_basis": "forecast_qty",
        "products": products,
    }


def get_vendor_options(
    client: OdooClient,
    catalog: dict[str, Any] | None = None,
    product_id: int = 0,
) -> dict[str, Any]:
    if isinstance(product_id, bool) or not isinstance(product_id, int) or product_id <= 0:
        raise OdooAPIError("product_id must be a positive integer.")

    fields = ["partner_id", "price", "min_qty", "delay", "product_id", "product_tmpl_id", "currency_id", "uom_id"]
    if catalog is not None:
        model = _model(catalog, "product.supplierinfo")
        if model is None:
            raise OdooAPIError("The product.supplierinfo model is not visible to the connected Odoo identity.")
        required = {"partner_id", "price", "min_qty", "delay", "product_id", "product_tmpl_id", "uom_id"}
        available = _field_names(model)
        missing = required - available
        if missing:
            raise OdooAPIError(
                "The product.supplierinfo model does not expose required vendor fields: " + ", ".join(sorted(missing))
            )
        fields = [name for name in fields if name in available]

    rows = client.call(
        "product.supplierinfo",
        "search_read",
        {
            "domain": [
                "|",
                ["product_id", "=", product_id],
                ["product_tmpl_id.product_variant_ids", "=", product_id],
            ],
            "fields": fields,
            "limit": 50,
            "offset": 0,
        },
    )
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise OdooAPIError("Odoo returned malformed vendor option records.")

    return {
        "tool": "get_vendor_options",
        "product_id": product_id,
        "vendors": rows,
    }


def search_purchase_orders(
    client: OdooClient,
    *,
    query: str = "",
    partner_id: int | None = None,
    state: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 20,
    offset: int = 0,
    order: str | None = None,
    fields: list[str] | None = None,
    filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from .apps.common import search_read_page

    domain: list[Any] = []
    if query.strip():
        domain.append(["name", "ilike", query.strip()])
    if partner_id is not None:
        if isinstance(partner_id, bool) or not isinstance(partner_id, int) or partner_id <= 0:
            raise OdooAPIError("partner_id must be a positive integer.")
        domain.append(["partner_id", "=", partner_id])
    if state is not None:
        if state not in PO_STATES:
            raise OdooAPIError(f"state must be one of: {', '.join(PO_STATES)}.")
        domain.append(["state", "=", state])

    rows, meta = search_read_page(
        client,
        "purchase.order",
        domain=domain,
        allowed_fields=PO_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        default_order="date_order desc",
        fields=fields,
        filters=filters,
        date_field="date_order",
        date_from=date_from,
        date_to=date_to,
    )
    return {"tool": "search_purchase_orders", "orders": rows, "meta": meta}


def list_open_purchase_lines(
    client: OdooClient,
    catalog: dict[str, Any] | None = None,
    product_id: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    limit = _bounded_limit(limit)
    fields = list(PO_LINE_FIELDS)
    if catalog is not None:
        model = _model(catalog, "purchase.order.line")
        if model is None:
            raise OdooAPIError("purchase.order.line is unavailable; install the Purchase app or grant metadata access.")
        available = _field_names(model)
        fields = [name for name in fields if name in available]
        if "order_id" not in fields or "product_id" not in fields:
            raise OdooAPIError("purchase.order.line lacks required fields for open-line analysis.")

    domain: list[Any] = []
    if product_id is not None:
        if isinstance(product_id, bool) or product_id <= 0:
            raise OdooAPIError("product_id must be a positive integer.")
        domain.append(["product_id", "=", product_id])
    if not domain:
        domain = [["id", ">", 0]]

    rows = client.call(
        "purchase.order.line",
        "search_read",
        {"domain": domain, "fields": fields, "limit": limit, "offset": 0},
    )
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise OdooAPIError("Odoo returned malformed purchase-line records.")

    open_lines = []
    for row in rows:
        state = row.get("state")
        if isinstance(state, str) and state in {"cancel", "done"}:
            continue
        product_qty = row.get("product_qty")
        qty_received = row.get("qty_received")
        if (
            isinstance(product_qty, (int, float))
            and not isinstance(product_qty, bool)
            and isinstance(qty_received, (int, float))
            and not isinstance(qty_received, bool)
            and qty_received >= product_qty
        ):
            continue
        open_lines.append(row)
    return {"tool": "list_open_purchase_lines", "lines": open_lines}


def get_purchase_order(
    client: OdooClient,
    catalog: dict[str, Any] | None = None,
    order_id: int = 0,
) -> dict[str, Any]:
    if isinstance(order_id, bool) or not isinstance(order_id, int) or order_id <= 0:
        raise OdooAPIError("order_id must be a positive integer.")
    fields = list(PO_FIELDS)
    if catalog is not None:
        model = _model(catalog, "purchase.order")
        if model is None:
            raise OdooAPIError("purchase.order is unavailable; install the Purchase app or grant metadata access.")
        available = _field_names(model)
        fields = [name for name in fields if name in available]

    rows = client.call("purchase.order", "read", {"ids": [order_id], "fields": fields})
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise OdooAPIError("Odoo returned malformed purchase-order records.")
    if not rows:
        raise OdooAPIError(f"Purchase order {order_id} was not found.")
    return {"tool": "get_purchase_order", "order": rows[0]}
