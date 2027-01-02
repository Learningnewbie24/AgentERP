"""Invoicing & Accounting (account.move, account.payment, account.journal) tools for Odoo 20."""

from __future__ import annotations

from typing import Any

from agent_erp.integrations.odoo.client import OdooAPIError, OdooClient

from .common import (
    bounded_limit,
    create_and_verify,
    iso_date,
    non_negative_float,
    optional_text,
    positive_float,
    positive_int,
    read_one,
    search_read,
    search_read_page,
    selection_value,
)

MOVE_STATES = ("draft", "posted", "cancel")
PAYMENT_STATES = ("draft", "paid", "reconciled", "canceled", "rejected")
PAYMENT_TYPES = ("outbound", "inbound")
PARTNER_TYPES = ("customer", "supplier")

MOVE_FIELDS = [
    "id",
    "name",
    "move_type",
    "partner_id",
    "invoice_date",
    "invoice_date_due",
    "date",
    "state",
    "payment_state",
    "amount_total",
    "amount_residual",
    "currency_id",
    "company_id",
    "journal_id",
    "ref",
    "invoice_line_ids",
]
MOVE_LINE_FIELDS = [
    "id",
    "move_id",
    "product_id",
    "name",
    "quantity",
    "price_unit",
    "account_id",
    "partner_id",
    "price_subtotal",
]
PAYMENT_FIELDS = [
    "id",
    "name",
    "payment_type",
    "partner_type",
    "partner_id",
    "amount",
    "currency_id",
    "date",
    "journal_id",
    "state",
    "memo",
    "company_id",
]
JOURNAL_FIELDS = ["id", "name", "code", "type", "company_id", "currency_id"]


def _search_moves(
    client: OdooClient,
    *,
    tool_name: str,
    move_types: list[str],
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
    domain: list[Any] = [["move_type", "in", move_types]]
    if query.strip():
        domain.append(["name", "ilike", query.strip()])
    if partner_id is not None:
        domain.append(["partner_id", "=", positive_int(partner_id, "partner_id")])
    if state is not None:
        domain.append(["state", "=", selection_value(state, "state", MOVE_STATES)])
    rows, meta = search_read_page(
        client,
        "account.move",
        domain=domain,
        allowed_fields=MOVE_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        default_order="invoice_date desc, id desc",
        fields=fields,
        filters=filters,
        date_field="invoice_date",
        date_from=date_from,
        date_to=date_to,
    )
    return {"tool": tool_name, "records": rows, "meta": meta}


def search_customer_invoices(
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
    return _search_moves(
        client,
        tool_name="search_customer_invoices",
        move_types=["out_invoice", "out_refund"],
        query=query,
        partner_id=partner_id,
        state=state,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
    )


def search_vendor_bills(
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
    return _search_moves(
        client,
        tool_name="search_vendor_bills",
        move_types=["in_invoice", "in_refund"],
        query=query,
        partner_id=partner_id,
        state=state,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
    )


def get_invoice_or_bill(client: OdooClient, *, move_id: int) -> dict[str, Any]:
    move = read_one(client, "account.move", move_id, MOVE_FIELDS)
    lines = search_read(
        client,
        "account.move.line",
        domain=[["move_id", "=", move["id"]], ["display_type", "=", "product"]],
        fields=MOVE_LINE_FIELDS,
        limit=50,
    )
    return {"tool": "get_invoice_or_bill", "move": move, "lines": lines}


def search_payments(
    client: OdooClient,
    *,
    partner_id: int | None = None,
    payment_type: str | None = None,
    state: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    domain: list[Any] = []
    if partner_id is not None:
        domain.append(["partner_id", "=", positive_int(partner_id, "partner_id")])
    if payment_type is not None:
        domain.append(["payment_type", "=", selection_value(payment_type, "payment_type", PAYMENT_TYPES)])
    if state is not None:
        domain.append(["state", "=", selection_value(state, "state", PAYMENT_STATES)])
    if not domain:
        domain = [["id", ">", 0]]
    rows = search_read(
        client,
        "account.payment",
        domain=domain,
        fields=PAYMENT_FIELDS,
        limit=bounded_limit(limit),
        order="date desc, id desc",
    )
    return {"tool": "search_payments", "payments": rows}


def list_journals(client: OdooClient, *, journal_type: str | None = None, limit: int = 50) -> dict[str, Any]:
    domain: list[Any] = []
    if journal_type is not None:
        allowed = ("sale", "purchase", "cash", "bank", "credit", "general")
        domain.append(["type", "=", selection_value(journal_type, "journal_type", allowed)])
    if not domain:
        domain = [["id", ">", 0]]
    rows = search_read(client, "account.journal", domain=domain, fields=JOURNAL_FIELDS, limit=bounded_limit(limit))
    return {"tool": "list_journals", "journals": rows}


def _normalize_invoice_lines(lines: Any) -> list[tuple[int, int, dict[str, Any]]]:
    if not isinstance(lines, list) or not lines or len(lines) > 50:
        raise OdooAPIError("lines must contain between 1 and 50 items.")
    commands: list[tuple[int, int, dict[str, Any]]] = []
    for line in lines:
        if not isinstance(line, dict):
            raise OdooAPIError("Each invoice line must be an object.")
        vals: dict[str, Any] = {
            "quantity": positive_float(line.get("quantity"), "line.quantity"),
            "price_unit": non_negative_float(line.get("price_unit"), "line.price_unit"),
        }
        if line.get("product_id") is not None:
            vals["product_id"] = positive_int(line["product_id"], "line.product_id")
        if line.get("account_id") is not None:
            vals["account_id"] = positive_int(line["account_id"], "line.account_id")
        desc = optional_text(line.get("name"), "line.name", max_length=500)
        if desc:
            vals["name"] = desc
        if "product_id" not in vals and "name" not in vals:
            raise OdooAPIError("Each invoice line needs product_id or name.")
        commands.append((0, 0, vals))
    return commands


def _create_draft_move(
    client: OdooClient,
    *,
    tool_name: str,
    move_type: str,
    partner_id: int,
    lines: list[dict[str, Any]],
    invoice_date: str | None = None,
    invoice_date_due: str | None = None,
    journal_id: int | None = None,
    currency_id: int | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "move_type": move_type,
        "partner_id": positive_int(partner_id, "partner_id"),
        "state": "draft",
        "invoice_line_ids": _normalize_invoice_lines(lines),
    }
    if invoice_date is not None:
        vals["invoice_date"] = iso_date(invoice_date, "invoice_date")
    if invoice_date_due is not None:
        vals["invoice_date_due"] = iso_date(invoice_date_due, "invoice_date_due")
    if journal_id is not None:
        vals["journal_id"] = positive_int(journal_id, "journal_id")
    if currency_id is not None:
        vals["currency_id"] = positive_int(currency_id, "currency_id")
    clean_ref = optional_text(ref, "ref", max_length=255)
    if clean_ref is not None:
        vals["ref"] = clean_ref
    record = create_and_verify(client, "account.move", vals, MOVE_FIELDS, expected_state="draft")
    return {"tool": tool_name, "status": "created", "move": record}


def create_draft_customer_invoice(
    client: OdooClient,
    *,
    partner_id: int,
    lines: list[dict[str, Any]],
    invoice_date: str | None = None,
    invoice_date_due: str | None = None,
    journal_id: int | None = None,
    currency_id: int | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    return _create_draft_move(
        client,
        tool_name="create_draft_customer_invoice",
        move_type="out_invoice",
        partner_id=partner_id,
        lines=lines,
        invoice_date=invoice_date,
        invoice_date_due=invoice_date_due,
        journal_id=journal_id,
        currency_id=currency_id,
        ref=ref,
    )


def create_draft_vendor_bill(
    client: OdooClient,
    *,
    partner_id: int,
    lines: list[dict[str, Any]],
    invoice_date: str | None = None,
    invoice_date_due: str | None = None,
    journal_id: int | None = None,
    currency_id: int | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    return _create_draft_move(
        client,
        tool_name="create_draft_vendor_bill",
        move_type="in_invoice",
        partner_id=partner_id,
        lines=lines,
        invoice_date=invoice_date,
        invoice_date_due=invoice_date_due,
        journal_id=journal_id,
        currency_id=currency_id,
        ref=ref,
    )


def create_draft_payment(
    client: OdooClient,
    *,
    partner_id: int,
    amount: float,
    payment_type: str,
    partner_type: str,
    journal_id: int,
    date: str | None = None,
    currency_id: int | None = None,
    memo: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "partner_id": positive_int(partner_id, "partner_id"),
        "amount": positive_float(amount, "amount"),
        "payment_type": selection_value(payment_type, "payment_type", PAYMENT_TYPES),
        "partner_type": selection_value(partner_type, "partner_type", PARTNER_TYPES),
        "journal_id": positive_int(journal_id, "journal_id"),
        "state": "draft",
    }
    if date is not None:
        vals["date"] = iso_date(date, "date")
    if currency_id is not None:
        vals["currency_id"] = positive_int(currency_id, "currency_id")
    clean_memo = optional_text(memo, "memo", max_length=255)
    if clean_memo is not None:
        vals["memo"] = clean_memo
    record = create_and_verify(client, "account.payment", vals, PAYMENT_FIELDS, expected_state="draft")
    return {"tool": "create_draft_payment", "status": "created", "payment": record}
