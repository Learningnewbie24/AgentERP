"""Sales (sale.order, sale.order.line) read and draft-write tools for Odoo 20."""

from __future__ import annotations

from typing import Any

from agent_erp.integrations.odoo.client import OdooAPIError, OdooClient

from .common import (
    create_and_verify,
    ensure_draft_state,
    iso_date,
    non_negative_float,
    optional_text,
    positive_float,
    positive_int,
    search_read,
    search_read_page,
    selection_value,
    update_and_verify,
)

SALE_ORDER_STATES = ("draft", "sent", "sale", "cancel")
SALE_ORDER_FIELDS = [
    "id",
    "name",
    "partner_id",
    "date_order",
    "validity_date",
    "state",
    "amount_total",
    "currency_id",
    "company_id",
    "client_order_ref",
    "note",
    "order_line",
]
SALE_LINE_FIELDS = [
    "id",
    "order_id",
    "product_id",
    "name",
    "product_uom_qty",
    "price_unit",
    "product_uom_id",
    "discount",
    "price_subtotal",
]


def search_sales_orders(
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
    domain: list[Any] = []
    if query.strip():
        domain.append(["name", "ilike", query.strip()])
    if partner_id is not None:
        domain.append(["partner_id", "=", positive_int(partner_id, "partner_id")])
    if state is not None:
        domain.append(["state", "=", selection_value(state, "state", SALE_ORDER_STATES)])
    rows, meta = search_read_page(
        client,
        "sale.order",
        domain=domain,
        allowed_fields=SALE_ORDER_FIELDS,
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
    return {"tool": "search_sales_orders", "orders": rows, "meta": meta}


def get_sales_order(client: OdooClient, *, order_id: int) -> dict[str, Any]:
    from .common import read_one

    order = read_one(client, "sale.order", order_id, SALE_ORDER_FIELDS)
    lines = search_read(
        client,
        "sale.order.line",
        domain=[["order_id", "=", order["id"]]],
        fields=SALE_LINE_FIELDS,
        limit=50,
    )
    return {"tool": "get_sales_order", "order": order, "lines": lines}


def _normalize_sale_lines(lines: Any) -> list[tuple[int, int, dict[str, Any]]]:
    if not isinstance(lines, list) or not lines or len(lines) > 50:
        raise OdooAPIError("lines must contain between 1 and 50 items.")
    commands: list[tuple[int, int, dict[str, Any]]] = []
    for line in lines:
        if not isinstance(line, dict):
            raise OdooAPIError("Each sales order line must be an object.")
        vals: dict[str, Any] = {
            "product_id": positive_int(line.get("product_id"), "line.product_id"),
            "product_uom_qty": positive_float(line.get("quantity"), "line.quantity"),
        }
        if line.get("price_unit") is not None:
            vals["price_unit"] = non_negative_float(line["price_unit"], "line.price_unit")
        if line.get("product_uom_id") is not None:
            vals["product_uom_id"] = positive_int(line["product_uom_id"], "line.product_uom_id")
        if line.get("discount") is not None:
            discount = non_negative_float(line["discount"], "line.discount")
            if discount > 100:
                raise OdooAPIError("line.discount cannot exceed 100.")
            vals["discount"] = discount
        desc = optional_text(line.get("name"), "line.name", max_length=500)
        if desc:
            vals["name"] = desc
        commands.append((0, 0, vals))
    return commands


def create_draft_sales_order(
    client: OdooClient,
    *,
    partner_id: int,
    lines: list[dict[str, Any]],
    company_id: int | None = None,
    validity_date: str | None = None,
    client_order_ref: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "partner_id": positive_int(partner_id, "partner_id"),
        "state": "draft",
        "order_line": _normalize_sale_lines(lines),
    }
    if company_id is not None:
        vals["company_id"] = positive_int(company_id, "company_id")
    if validity_date is not None:
        vals["validity_date"] = iso_date(validity_date, "validity_date")
    ref = optional_text(client_order_ref, "client_order_ref", max_length=255)
    if ref is not None:
        vals["client_order_ref"] = ref
    note_clean = optional_text(note, "note")
    if note_clean is not None:
        vals["note"] = note_clean
    record = create_and_verify(client, "sale.order", vals, SALE_ORDER_FIELDS, expected_state="draft")
    return {"tool": "create_draft_sales_order", "status": "created", "order": record}


def update_draft_sales_order(
    client: OdooClient,
    *,
    order_id: int,
    validity_date: str | None = None,
    client_order_ref: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    ensure_draft_state(client, "sale.order", order_id, allowed_states=("draft",))
    vals: dict[str, Any] = {}
    if validity_date is not None:
        vals["validity_date"] = iso_date(validity_date, "validity_date")
    ref = optional_text(client_order_ref, "client_order_ref", max_length=255)
    if ref is not None:
        vals["client_order_ref"] = ref
    note_clean = optional_text(note, "note")
    if note_clean is not None:
        vals["note"] = note_clean
    if not vals:
        raise OdooAPIError("Provide at least one field to update on the draft sales order.")
    record = update_and_verify(client, "sale.order", order_id, vals, SALE_ORDER_FIELDS)
    return {"tool": "update_draft_sales_order", "status": "updated", "order": record}
