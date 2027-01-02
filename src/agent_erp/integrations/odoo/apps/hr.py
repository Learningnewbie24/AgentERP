"""Employees, Departments & Attendance (hr.employee, hr.department, hr.attendance) tools for Odoo 20."""

from __future__ import annotations

from typing import Any

from agent_erp.integrations.odoo.client import OdooAPIError, OdooClient

from .common import (
    create_and_verify,
    iso_datetime,
    optional_text,
    positive_int,
    read_one,
    required_text,
    search_read_page,
    update_and_verify,
)

EMPLOYEE_FIELDS = [
    "id",
    "name",
    "job_title",
    "work_email",
    "work_phone",
    "department_id",
    "job_id",
    "parent_id",
    "company_id",
    "active",
]
DEPARTMENT_FIELDS = ["id", "name", "manager_id", "parent_id", "company_id", "active"]
ATTENDANCE_FIELDS = ["id", "employee_id", "check_in", "check_out", "worked_hours"]
USER_FIELDS = ["id", "name", "login", "email", "partner_id", "company_id", "active"]


def search_users(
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
        q = query.strip()
        domain.extend(["|", ["name", "ilike", q], ["login", "ilike", q]])
    rows, meta = search_read_page(
        client,
        "res.users",
        domain=domain,
        allowed_fields=USER_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
    )
    return {"tool": "search_users", "users": rows, "meta": meta}


def search_employees(
    client: OdooClient,
    *,
    query: str = "",
    department_id: int | None = None,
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
    if department_id is not None:
        domain.append(["department_id", "=", positive_int(department_id, "department_id")])
    rows, meta = search_read_page(
        client,
        "hr.employee",
        domain=domain,
        allowed_fields=EMPLOYEE_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
    )
    return {"tool": "search_employees", "employees": rows, "meta": meta}


def get_employee(client: OdooClient, *, employee_id: int) -> dict[str, Any]:
    return {"tool": "get_employee", "employee": read_one(client, "hr.employee", employee_id, EMPLOYEE_FIELDS)}


def list_departments(client: OdooClient, *, query: str = "", limit: int = 50) -> dict[str, Any]:
    domain: list[Any] = [["active", "=", True]]
    if query.strip():
        domain.append(["name", "ilike", query.strip()])
    rows, meta = search_read_page(client, "hr.department", domain=domain, allowed_fields=DEPARTMENT_FIELDS, limit=limit)
    return {"tool": "list_departments", "departments": rows, "meta": meta}


def search_attendance(
    client: OdooClient,
    *,
    employee_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 20,
    offset: int = 0,
    order: str | None = None,
    fields: list[str] | None = None,
    filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    domain: list[Any] = []
    if employee_id is not None:
        domain.append(["employee_id", "=", positive_int(employee_id, "employee_id")])
    rows, meta = search_read_page(
        client,
        "hr.attendance",
        domain=domain,
        allowed_fields=ATTENDANCE_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        default_order="check_in desc",
        fields=fields,
        filters=filters,
        date_field="check_in",
        date_from=date_from,
        date_to=date_to,
        date_is_datetime=True,
    )
    return {"tool": "search_attendance", "records": rows, "meta": meta}


def create_employee(
    client: OdooClient,
    *,
    name: str,
    job_title: str | None = None,
    work_email: str | None = None,
    work_phone: str | None = None,
    department_id: int | None = None,
    job_id: int | None = None,
    parent_id: int | None = None,
    company_id: int | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {"name": required_text(name, "name", max_length=255)}
    for key, val in (("job_title", job_title), ("work_email", work_email), ("work_phone", work_phone)):
        cleaned = optional_text(val, key, max_length=255)
        if cleaned is not None:
            vals[key] = cleaned
    for int_key, int_val in (
        ("department_id", department_id),
        ("job_id", job_id),
        ("parent_id", parent_id),
        ("company_id", company_id),
    ):
        if int_val is not None:
            vals[int_key] = positive_int(int_val, int_key)
    record = create_and_verify(client, "hr.employee", vals, EMPLOYEE_FIELDS)
    return {"tool": "create_employee", "status": "created", "employee": record}


def update_employee(
    client: OdooClient,
    *,
    employee_id: int,
    job_title: str | None = None,
    work_email: str | None = None,
    work_phone: str | None = None,
    department_id: int | None = None,
    job_id: int | None = None,
    parent_id: int | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {}
    for key, val in (("job_title", job_title), ("work_email", work_email), ("work_phone", work_phone)):
        cleaned = optional_text(val, key, max_length=255)
        if cleaned is not None:
            vals[key] = cleaned
    for int_key, int_val in (("department_id", department_id), ("job_id", job_id), ("parent_id", parent_id)):
        if int_val is not None:
            vals[int_key] = positive_int(int_val, int_key)
    if not vals:
        raise OdooAPIError("Provide at least one field to update on the employee.")
    record = update_and_verify(client, "hr.employee", employee_id, vals, EMPLOYEE_FIELDS)
    return {"tool": "update_employee", "status": "updated", "employee": record}


def create_department(
    client: OdooClient,
    *,
    name: str,
    manager_id: int | None = None,
    parent_id: int | None = None,
    company_id: int | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {"name": required_text(name, "name", max_length=255)}
    if manager_id is not None:
        vals["manager_id"] = positive_int(manager_id, "manager_id")
    if parent_id is not None:
        vals["parent_id"] = positive_int(parent_id, "parent_id")
    if company_id is not None:
        vals["company_id"] = positive_int(company_id, "company_id")
    record = create_and_verify(client, "hr.department", vals, DEPARTMENT_FIELDS)
    return {"tool": "create_department", "status": "created", "department": record}


def create_attendance_entry(
    client: OdooClient,
    *,
    employee_id: int,
    check_in: str,
    check_out: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "employee_id": positive_int(employee_id, "employee_id"),
        "check_in": iso_datetime(check_in, "check_in"),
    }
    if check_out is not None:
        vals["check_out"] = iso_datetime(check_out, "check_out")
    record = create_and_verify(client, "hr.attendance", vals, ATTENDANCE_FIELDS)
    return {"tool": "create_attendance_entry", "status": "created", "record": record}
