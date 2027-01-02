"""Contacts (res.partner) read and safe-write tools for Odoo 20."""

from __future__ import annotations

from typing import Any

from agent_erp.integrations.odoo.client import OdooAPIError, OdooClient

from .common import (
    create_and_verify,
    optional_text,
    positive_int,
    read_one,
    required_text,
    search_read_page,
    update_and_verify,
)

CONTACT_FIELDS = [
    "id",
    "name",
    "email",
    "phone",
    "is_company",
    "street",
    "city",
    "zip",
    "country_id",
    "vat",
    "active",
]


def search_contacts(
    client: OdooClient,
    *,
    query: str = "",
    email: str | None = None,
    companies_only: bool = False,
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
    if companies_only:
        domain.append(["is_company", "=", True])
    if query.strip():
        domain.append(["name", "ilike", query.strip()])
    if email and email.strip():
        domain.append(["email", "ilike", email.strip()])
    rows, meta = search_read_page(
        client,
        "res.partner",
        domain=domain,
        allowed_fields=CONTACT_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
    )
    return {"tool": "search_contacts", "contacts": rows, "meta": meta}


def get_contact(client: OdooClient, *, contact_id: int) -> dict[str, Any]:
    return {"tool": "get_contact", "contact": read_one(client, "res.partner", contact_id, CONTACT_FIELDS)}


def create_contact(
    client: OdooClient,
    *,
    name: str,
    email: str | None = None,
    phone: str | None = None,
    is_company: bool = False,
    street: str | None = None,
    city: str | None = None,
    zip: str | None = None,
    country_id: int | None = None,
    vat: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "name": required_text(name, "name", max_length=255),
        "is_company": bool(is_company),
    }
    for key, val in (
        ("email", email),
        ("phone", phone),
        ("street", street),
        ("city", city),
        ("zip", zip),
        ("vat", vat),
    ):
        cleaned = optional_text(val, key, max_length=255)
        if cleaned is not None:
            vals[key] = cleaned
    if country_id is not None:
        vals["country_id"] = positive_int(country_id, "country_id")
    record = create_and_verify(client, "res.partner", vals, CONTACT_FIELDS)
    return {"tool": "create_contact", "status": "created", "contact": record}


def update_contact(
    client: OdooClient,
    *,
    contact_id: int,
    name: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    street: str | None = None,
    city: str | None = None,
    zip: str | None = None,
    country_id: int | None = None,
    vat: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {}
    for key, val in (
        ("name", name),
        ("email", email),
        ("phone", phone),
        ("street", street),
        ("city", city),
        ("zip", zip),
        ("vat", vat),
    ):
        cleaned = optional_text(val, key, max_length=255)
        if cleaned is not None:
            vals[key] = cleaned
    if country_id is not None:
        vals["country_id"] = positive_int(country_id, "country_id")
    if not vals:
        raise OdooAPIError("Provide at least one contact field to update.")
    record = update_and_verify(client, "res.partner", contact_id, vals, CONTACT_FIELDS)
    return {"tool": "update_contact", "status": "updated", "contact": record}
