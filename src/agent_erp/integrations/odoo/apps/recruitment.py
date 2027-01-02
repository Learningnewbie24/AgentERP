"""Recruitment (hr.job, hr.applicant) read and write tools for Odoo 20.

Note: In Odoo 20, `hr.applicant` uses `partner_name` (no `name` or `user_id` fields).
"""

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
    selection_value,
    update_and_verify,
)

APPLICANT_PRIORITIES = ("0", "1", "2", "3")
JOB_FIELDS = [
    "id",
    "name",
    "department_id",
    "company_id",
    "address_id",
    "no_of_recruitment",
    "expected_employees",
    "description",
    "active",
]
APPLICANT_FIELDS = [
    "id",
    "partner_name",
    "email_from",
    "partner_phone",
    "job_id",
    "department_id",
    "stage_id",
    "priority",
    "active",
    "company_id",
]


def search_open_positions(
    client: OdooClient,
    *,
    query: str = "",
    department_id: int | None = None,
    limit: int = 20,
    offset: int = 0,
    order: str | None = None,
    fields: list[str] | None = None,
    filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    domain: list[Any] = [["active", "=", True]]
    if query.strip():
        domain.append(["name", "ilike", query.strip()])
    if department_id is not None:
        domain.append(["department_id", "=", positive_int(department_id, "department_id")])
    rows, meta = search_read_page(
        client,
        "hr.job",
        domain=domain,
        allowed_fields=JOB_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
    )
    return {"tool": "search_open_positions", "positions": rows, "meta": meta}


def search_applicants(
    client: OdooClient,
    *,
    query: str = "",
    job_id: int | None = None,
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
        domain.append(["partner_name", "ilike", query.strip()])
    if job_id is not None:
        domain.append(["job_id", "=", positive_int(job_id, "job_id")])
    rows, meta = search_read_page(
        client,
        "hr.applicant",
        domain=domain,
        allowed_fields=APPLICANT_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
    )
    return {"tool": "search_applicants", "applicants": rows, "meta": meta}


def get_job_position(client: OdooClient, *, job_id: int) -> dict[str, Any]:
    return {"tool": "get_job_position", "position": read_one(client, "hr.job", job_id, JOB_FIELDS)}


def get_applicant(client: OdooClient, *, applicant_id: int) -> dict[str, Any]:
    return {"tool": "get_applicant", "applicant": read_one(client, "hr.applicant", applicant_id, APPLICANT_FIELDS)}


def create_job_position(
    client: OdooClient,
    *,
    name: str,
    department_id: int | None = None,
    company_id: int | None = None,
    no_of_recruitment: int = 1,
    description: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "name": required_text(name, "name", max_length=255),
        "no_of_recruitment": positive_int(no_of_recruitment, "no_of_recruitment"),
    }
    if department_id is not None:
        vals["department_id"] = positive_int(department_id, "department_id")
    if company_id is not None:
        vals["company_id"] = positive_int(company_id, "company_id")
    desc = optional_text(description, "description")
    if desc is not None:
        vals["description"] = desc
    record = create_and_verify(client, "hr.job", vals, JOB_FIELDS)
    return {"tool": "create_job_position", "status": "created", "position": record}


def update_job_position(
    client: OdooClient,
    *,
    job_id: int,
    name: str | None = None,
    department_id: int | None = None,
    no_of_recruitment: int | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {}
    if name is not None:
        vals["name"] = required_text(name, "name", max_length=255)
    if department_id is not None:
        vals["department_id"] = positive_int(department_id, "department_id")
    if no_of_recruitment is not None:
        vals["no_of_recruitment"] = positive_int(no_of_recruitment, "no_of_recruitment")
    desc = optional_text(description, "description")
    if desc is not None:
        vals["description"] = desc
    if not vals:
        raise OdooAPIError("Provide at least one field to update on the job position.")
    record = update_and_verify(client, "hr.job", job_id, vals, JOB_FIELDS)
    return {"tool": "update_job_position", "status": "updated", "position": record}


def create_applicant(
    client: OdooClient,
    *,
    partner_name: str,
    email_from: str | None = None,
    partner_phone: str | None = None,
    job_id: int | None = None,
    department_id: int | None = None,
    priority: str = "0",
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "partner_name": required_text(partner_name, "partner_name", max_length=255),
        "priority": selection_value(priority, "priority", APPLICANT_PRIORITIES),
    }
    email = optional_text(email_from, "email_from", max_length=255)
    if email is not None:
        vals["email_from"] = email
    phone = optional_text(partner_phone, "partner_phone", max_length=64)
    if phone is not None:
        vals["partner_phone"] = phone
    if job_id is not None:
        vals["job_id"] = positive_int(job_id, "job_id")
    if department_id is not None:
        vals["department_id"] = positive_int(department_id, "department_id")
    record = create_and_verify(client, "hr.applicant", vals, APPLICANT_FIELDS)
    return {"tool": "create_applicant", "status": "created", "applicant": record}


def update_applicant(
    client: OdooClient,
    *,
    applicant_id: int,
    partner_name: str | None = None,
    email_from: str | None = None,
    partner_phone: str | None = None,
    job_id: int | None = None,
    priority: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {}
    if partner_name is not None:
        vals["partner_name"] = required_text(partner_name, "partner_name", max_length=255)
    if email_from is not None:
        vals["email_from"] = optional_text(email_from, "email_from", max_length=255)
    if partner_phone is not None:
        vals["partner_phone"] = optional_text(partner_phone, "partner_phone", max_length=64)
    if job_id is not None:
        vals["job_id"] = positive_int(job_id, "job_id")
    if priority is not None:
        vals["priority"] = selection_value(priority, "priority", APPLICANT_PRIORITIES)
    if not vals:
        raise OdooAPIError("Provide at least one field to update on the applicant.")
    record = update_and_verify(client, "hr.applicant", applicant_id, vals, APPLICANT_FIELDS)
    return {"tool": "update_applicant", "status": "updated", "applicant": record}
