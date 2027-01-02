"""Expenses (hr.expense) read and draft-write tools for Odoo 20.

Note: `hr.expense.sheet` was removed in Odoo 20; expenses live directly on `hr.expense`.
"""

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
    read_one,
    required_text,
    search_read_page,
    selection_value,
    update_and_verify,
)

EXPENSE_STATES = ("draft", "submitted", "approved", "posted", "in_payment", "paid", "refused")
PAYMENT_MODES = ("own_account", "company_account")
EXPENSE_FIELDS = [
    "id",
    "name",
    "employee_id",
    "product_id",
    "date",
    "quantity",
    "price_unit",
    "total_amount",
    "total_amount_currency",
    "currency_id",
    "payment_mode",
    "state",
    "description",
    "company_id",
]


def search_expenses(
    client: OdooClient,
    *,
    query: str = "",
    employee_id: int | None = None,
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
    if employee_id is not None:
        domain.append(["employee_id", "=", positive_int(employee_id, "employee_id")])
    if state is not None:
        domain.append(["state", "=", selection_value(state, "state", EXPENSE_STATES)])
    rows, meta = search_read_page(
        client,
        "hr.expense",
        domain=domain,
        allowed_fields=EXPENSE_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        default_order="date desc",
        fields=fields,
        filters=filters,
        date_field="date",
        date_from=date_from,
        date_to=date_to,
    )
    return {"tool": "search_expenses", "expenses": rows, "meta": meta}


def get_expense(client: OdooClient, *, expense_id: int) -> dict[str, Any]:
    return {"tool": "get_expense", "expense": read_one(client, "hr.expense", expense_id, EXPENSE_FIELDS)}


def create_draft_expense(
    client: OdooClient,
    *,
    name: str,
    employee_id: int,
    currency_id: int,
    quantity: float = 1.0,
    total_amount_currency: float | None = None,
    price_unit: float | None = None,
    product_id: int | None = None,
    date: str | None = None,
    payment_mode: str = "own_account",
    description: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "name": required_text(name, "name", max_length=255),
        "employee_id": positive_int(employee_id, "employee_id"),
        "currency_id": positive_int(currency_id, "currency_id"),
        "quantity": positive_float(quantity, "quantity"),
        "payment_mode": selection_value(payment_mode, "payment_mode", PAYMENT_MODES),
    }
    if total_amount_currency is not None:
        vals["total_amount_currency"] = non_negative_float(total_amount_currency, "total_amount_currency")
    if price_unit is not None:
        vals["price_unit"] = non_negative_float(price_unit, "price_unit")
    if product_id is not None:
        vals["product_id"] = positive_int(product_id, "product_id")
    if date is not None:
        vals["date"] = iso_date(date, "date")
    desc = optional_text(description, "description")
    if desc is not None:
        vals["description"] = desc
    record = create_and_verify(client, "hr.expense", vals, EXPENSE_FIELDS, expected_state="draft")
    return {"tool": "create_draft_expense", "status": "created", "expense": record}


def update_draft_expense(
    client: OdooClient,
    *,
    expense_id: int,
    name: str | None = None,
    quantity: float | None = None,
    total_amount_currency: float | None = None,
    date: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    ensure_draft_state(client, "hr.expense", expense_id, allowed_states=("draft",))
    vals: dict[str, Any] = {}
    if name is not None:
        vals["name"] = required_text(name, "name", max_length=255)
    if quantity is not None:
        vals["quantity"] = positive_float(quantity, "quantity")
    if total_amount_currency is not None:
        vals["total_amount_currency"] = non_negative_float(total_amount_currency, "total_amount_currency")
    if date is not None:
        vals["date"] = iso_date(date, "date")
    desc = optional_text(description, "description")
    if desc is not None:
        vals["description"] = desc
    if not vals:
        raise OdooAPIError("Provide at least one field to update on the draft expense.")
    record = update_and_verify(client, "hr.expense", expense_id, vals, EXPENSE_FIELDS)
    return {"tool": "update_draft_expense", "status": "updated", "expense": record}
