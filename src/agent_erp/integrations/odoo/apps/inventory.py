"""Inventory & Products (product.template, product.product, stock.*) tools for Odoo 20."""

from __future__ import annotations

from typing import Any

from agent_erp.integrations.odoo.client import OdooAPIError, OdooClient

from .common import (
    bounded_limit,
    create_and_verify,
    iso_datetime,
    non_negative_float,
    optional_text,
    positive_float,
    positive_int,
    read_one,
    required_text,
    search_read,
    search_read_page,
    selection_value,
    update_and_verify,
)

PRODUCT_TYPES = ("consu", "service", "combo")
PICKING_STATES = ("draft", "waiting", "confirmed", "assigned", "done", "cancel")

PRODUCT_FIELDS = [
    "id",
    "name",
    "default_code",
    "barcode",
    "type",
    "list_price",
    "standard_price",
    "categ_id",
    "uom_id",
    "sale_ok",
    "purchase_ok",
    "active",
]
PRODUCT_VARIANT_FIELDS = [
    "id",
    "name",
    "default_code",
    "barcode",
    "qty_available",
    "free_qty",
    "virtual_available",
    "incoming_qty",
    "outgoing_qty",
    "uom_id",
    "list_price",
    "standard_price",
]
QUANT_FIELDS = ["id", "product_id", "location_id", "quantity", "reserved_quantity", "available_quantity", "company_id"]
PICKING_FIELDS = [
    "id",
    "name",
    "origin",
    "partner_id",
    "picking_type_id",
    "location_id",
    "location_dest_id",
    "scheduled_date",
    "date_done",
    "state",
    "move_ids",
    "company_id",
]


def search_products(
    client: OdooClient,
    *,
    query: str = "",
    active_only: bool = True,
    limit: int = 20,
    offset: int = 0,
    order: str | None = None,
    fields: list[str] | None = None,
    filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    domain: list[Any] = []
    if active_only:
        domain.append(["active", "=", True])
    if query.strip():
        domain.append(["name", "ilike", query.strip()])
    rows, meta = search_read_page(
        client,
        "product.product",
        domain=domain,
        allowed_fields=PRODUCT_VARIANT_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
    )
    return {"tool": "search_products", "products": rows, "meta": meta}


def get_product(client: OdooClient, *, product_id: int) -> dict[str, Any]:
    return {"tool": "get_product", "product": read_one(client, "product.product", product_id, PRODUCT_VARIANT_FIELDS)}


def get_product_template(client: OdooClient, *, product_template_id: int) -> dict[str, Any]:
    return {
        "tool": "get_product_template",
        "product": read_one(client, "product.template", product_template_id, PRODUCT_FIELDS),
    }


def search_stock_quants(
    client: OdooClient,
    *,
    product_id: int | None = None,
    location_id: int | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    domain: list[Any] = []
    if product_id is not None:
        domain.append(["product_id", "=", positive_int(product_id, "product_id")])
    if location_id is not None:
        domain.append(["location_id", "=", positive_int(location_id, "location_id")])
    if not domain:
        domain = [["quantity", ">", 0]]
    rows = search_read(client, "stock.quant", domain=domain, fields=QUANT_FIELDS, limit=bounded_limit(limit))
    return {"tool": "search_stock_quants", "quants": rows}


def search_inventory_transfers(
    client: OdooClient,
    *,
    query: str = "",
    state: str | None = None,
    partner_id: int | None = None,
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
    if state is not None:
        domain.append(["state", "=", selection_value(state, "state", PICKING_STATES)])
    if partner_id is not None:
        domain.append(["partner_id", "=", positive_int(partner_id, "partner_id")])
    rows, meta = search_read_page(
        client,
        "stock.picking",
        domain=domain,
        allowed_fields=PICKING_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        default_order="id desc",
        fields=fields,
        filters=filters,
        date_field="scheduled_date",
        date_from=date_from,
        date_to=date_to,
        date_is_datetime=True,
    )
    return {"tool": "search_inventory_transfers", "transfers": rows, "meta": meta}


def list_warehouses_and_locations(client: OdooClient, *, limit: int = 50) -> dict[str, Any]:
    warehouses = search_read(
        client,
        "stock.warehouse",
        domain=[["id", ">", 0]],
        fields=["id", "name", "code", "lot_stock_id", "company_id"],
        limit=bounded_limit(limit),
    )
    locations = search_read(
        client,
        "stock.location",
        domain=[["usage", "=", "internal"]],
        fields=["id", "name", "complete_name", "usage", "company_id"],
        limit=bounded_limit(limit),
    )
    return {"tool": "list_warehouses_and_locations", "warehouses": warehouses, "locations": locations}


def create_product(
    client: OdooClient,
    *,
    name: str,
    product_type: str = "consu",
    default_code: str | None = None,
    barcode: str | None = None,
    list_price: float | None = None,
    standard_price: float | None = None,
    uom_id: int | None = None,
    categ_id: int | None = None,
    sale_ok: bool = True,
    purchase_ok: bool = True,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "name": required_text(name, "name", max_length=255),
        "type": selection_value(product_type, "product_type", PRODUCT_TYPES),
        "sale_ok": bool(sale_ok),
        "purchase_ok": bool(purchase_ok),
    }
    code = optional_text(default_code, "default_code", max_length=128)
    if code is not None:
        vals["default_code"] = code
    bc = optional_text(barcode, "barcode", max_length=128)
    if bc is not None:
        vals["barcode"] = bc
    if list_price is not None:
        vals["list_price"] = non_negative_float(list_price, "list_price")
    if standard_price is not None:
        vals["standard_price"] = non_negative_float(standard_price, "standard_price")
    if uom_id is not None:
        vals["uom_id"] = positive_int(uom_id, "uom_id")
    if categ_id is not None:
        vals["categ_id"] = positive_int(categ_id, "categ_id")
    record = create_and_verify(client, "product.template", vals, PRODUCT_FIELDS)
    return {"tool": "create_product", "status": "created", "product": record}


def update_product(
    client: OdooClient,
    *,
    product_template_id: int,
    name: str | None = None,
    default_code: str | None = None,
    barcode: str | None = None,
    list_price: float | None = None,
    standard_price: float | None = None,
    sale_ok: bool | None = None,
    purchase_ok: bool | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {}
    if name is not None:
        vals["name"] = required_text(name, "name", max_length=255)
    if default_code is not None:
        vals["default_code"] = optional_text(default_code, "default_code", max_length=128)
    if barcode is not None:
        vals["barcode"] = optional_text(barcode, "barcode", max_length=128)
    if list_price is not None:
        vals["list_price"] = non_negative_float(list_price, "list_price")
    if standard_price is not None:
        vals["standard_price"] = non_negative_float(standard_price, "standard_price")
    if sale_ok is not None:
        vals["sale_ok"] = bool(sale_ok)
    if purchase_ok is not None:
        vals["purchase_ok"] = bool(purchase_ok)
    if not vals:
        raise OdooAPIError("Provide at least one product field to update.")
    record = update_and_verify(client, "product.template", product_template_id, vals, PRODUCT_FIELDS)
    return {"tool": "update_product", "status": "updated", "product": record}


def create_draft_inventory_transfer(
    client: OdooClient,
    *,
    picking_type_id: int,
    location_id: int,
    location_dest_id: int,
    moves: list[dict[str, Any]],
    partner_id: int | None = None,
    origin: str | None = None,
    scheduled_date: str | None = None,
) -> dict[str, Any]:
    if not isinstance(moves, list) or not moves or len(moves) > 50:
        raise OdooAPIError("moves must contain between 1 and 50 items.")
    loc_src = positive_int(location_id, "location_id")
    loc_dst = positive_int(location_dest_id, "location_dest_id")
    move_commands = []
    for move in moves:
        if not isinstance(move, dict):
            raise OdooAPIError("Each stock move must be an object.")
        move_vals: dict[str, Any] = {
            "product_id": positive_int(move.get("product_id"), "move.product_id"),
            "product_uom_qty": positive_float(move.get("quantity"), "move.quantity"),
            "uom_id": positive_int(move.get("uom_id"), "move.uom_id"),
            "location_id": loc_src,
            "location_dest_id": loc_dst,
        }
        move_commands.append((0, 0, move_vals))
    vals: dict[str, Any] = {
        "picking_type_id": positive_int(picking_type_id, "picking_type_id"),
        "location_id": loc_src,
        "location_dest_id": loc_dst,
        "move_ids": move_commands,
    }
    if partner_id is not None:
        vals["partner_id"] = positive_int(partner_id, "partner_id")
    orig = optional_text(origin, "origin", max_length=255)
    if orig is not None:
        vals["origin"] = orig
    if scheduled_date is not None:
        vals["scheduled_date"] = iso_datetime(scheduled_date, "scheduled_date")
    record = create_and_verify(client, "stock.picking", vals, PICKING_FIELDS, expected_state="draft")
    return {"tool": "create_draft_inventory_transfer", "status": "created", "transfer": record}
