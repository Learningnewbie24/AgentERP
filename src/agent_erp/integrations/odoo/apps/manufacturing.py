"""Manufacturing (mrp.production, mrp.bom) read and draft-write tools for Odoo 20."""

from __future__ import annotations

from typing import Any

from agent_erp.integrations.odoo.client import OdooAPIError, OdooClient

from .common import (
    bounded_limit,
    create_and_verify,
    ensure_draft_state,
    iso_datetime,
    optional_text,
    positive_float,
    positive_int,
    read_one,
    search_read,
    search_read_page,
    selection_value,
    update_and_verify,
)

MO_STATES = ("draft", "confirmed", "progress", "to_close", "done", "cancel")
MO_FIELDS = [
    "id",
    "name",
    "product_id",
    "product_qty",
    "uom_id",
    "bom_id",
    "state",
    "date_start",
    "date_finished",
    "origin",
    "company_id",
    "location_src_id",
    "location_dest_id",
    "picking_type_id",
]
BOM_FIELDS = ["id", "product_tmpl_id", "product_id", "product_qty", "uom_id", "type", "code", "company_id"]


def search_manufacturing_orders(
    client: OdooClient,
    *,
    query: str = "",
    product_id: int | None = None,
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
    if product_id is not None:
        domain.append(["product_id", "=", positive_int(product_id, "product_id")])
    if state is not None:
        domain.append(["state", "=", selection_value(state, "state", MO_STATES)])
    rows, meta = search_read_page(
        client,
        "mrp.production",
        domain=domain,
        allowed_fields=MO_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        default_order="id desc",
        fields=fields,
        filters=filters,
        date_field="date_start",
        date_from=date_from,
        date_to=date_to,
        date_is_datetime=True,
    )
    return {"tool": "search_manufacturing_orders", "orders": rows, "meta": meta}


def get_manufacturing_order(client: OdooClient, *, order_id: int) -> dict[str, Any]:
    return {
        "tool": "get_manufacturing_order",
        "order": read_one(client, "mrp.production", order_id, MO_FIELDS),
    }


def search_bills_of_material(
    client: OdooClient,
    *,
    product_tmpl_id: int | None = None,
    code: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    domain: list[Any] = []
    if product_tmpl_id is not None:
        domain.append(["product_tmpl_id", "=", positive_int(product_tmpl_id, "product_tmpl_id")])
    if code and code.strip():
        domain.append(["code", "ilike", code.strip()])
    if not domain:
        domain = [["id", ">", 0]]
    rows = search_read(client, "mrp.bom", domain=domain, fields=BOM_FIELDS, limit=bounded_limit(limit))
    return {"tool": "search_bills_of_material", "boms": rows}


def create_draft_manufacturing_order(
    client: OdooClient,
    *,
    product_id: int,
    product_qty: float,
    uom_id: int,
    bom_id: int | None = None,
    date_start: str | None = None,
    origin: str | None = None,
    company_id: int | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "product_id": positive_int(product_id, "product_id"),
        "product_qty": positive_float(product_qty, "product_qty"),
        "uom_id": positive_int(uom_id, "uom_id"),
        "state": "draft",
    }
    if bom_id is not None:
        vals["bom_id"] = positive_int(bom_id, "bom_id")
    if date_start is not None:
        vals["date_start"] = iso_datetime(date_start, "date_start")
    orig = optional_text(origin, "origin", max_length=255)
    if orig is not None:
        vals["origin"] = orig
    if company_id is not None:
        vals["company_id"] = positive_int(company_id, "company_id")
    record = create_and_verify(client, "mrp.production", vals, MO_FIELDS, expected_state="draft")
    return {"tool": "create_draft_manufacturing_order", "status": "created", "order": record}


def update_draft_manufacturing_order(
    client: OdooClient,
    *,
    order_id: int,
    product_qty: float | None = None,
    date_start: str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    ensure_draft_state(client, "mrp.production", order_id, allowed_states=("draft",))
    vals: dict[str, Any] = {}
    if product_qty is not None:
        vals["product_qty"] = positive_float(product_qty, "product_qty")
    if date_start is not None:
        vals["date_start"] = iso_datetime(date_start, "date_start")
    orig = optional_text(origin, "origin", max_length=255)
    if orig is not None:
        vals["origin"] = orig
    if not vals:
        raise OdooAPIError("Provide at least one field to update on the draft manufacturing order.")
    record = update_and_verify(client, "mrp.production", order_id, vals, MO_FIELDS)
    return {"tool": "update_draft_manufacturing_order", "status": "updated", "order": record}
