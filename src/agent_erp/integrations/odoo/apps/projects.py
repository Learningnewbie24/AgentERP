"""Project & Tasks (project.project, project.task) read and write tools for Odoo 20."""

from __future__ import annotations

from typing import Any

from agent_erp.integrations.odoo.client import OdooAPIError, OdooClient

from .common import (
    create_and_verify,
    iso_date,
    optional_text,
    positive_int,
    read_one,
    required_text,
    search_read_page,
    selection_value,
    update_and_verify,
)

TASK_PRIORITIES = ("0", "1", "2", "3")
PROJECT_VISIBILITIES = ("followers", "invited_users", "employees", "portal")

PROJECT_FIELDS = ["id", "name", "user_id", "partner_id", "date_start", "date", "privacy_visibility", "active"]
TASK_FIELDS = [
    "id",
    "name",
    "project_id",
    "user_ids",
    "partner_id",
    "stage_id",
    "priority",
    "date_deadline",
    "state",
    "description",
    "active",
]


def search_projects(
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
        "project.project",
        domain=domain,
        allowed_fields=PROJECT_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
    )
    return {"tool": "search_projects", "projects": rows, "meta": meta}


def search_project_tasks(
    client: OdooClient,
    *,
    query: str = "",
    project_id: int | None = None,
    active_only: bool = True,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 20,
    offset: int = 0,
    order: str | None = None,
    fields: list[str] | None = None,
    filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    domain: list[Any] = []
    if active_only:
        domain.append(["active", "=", True])
    if project_id is not None:
        domain.append(["project_id", "=", positive_int(project_id, "project_id")])
    if query.strip():
        domain.append(["name", "ilike", query.strip()])
    rows, meta = search_read_page(
        client,
        "project.task",
        domain=domain,
        allowed_fields=TASK_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        fields=fields,
        filters=filters,
        date_field="date_deadline",
        date_from=date_from,
        date_to=date_to,
    )
    return {"tool": "search_project_tasks", "tasks": rows, "meta": meta}


def get_project_task(client: OdooClient, *, task_id: int) -> dict[str, Any]:
    return {"tool": "get_project_task", "task": read_one(client, "project.task", task_id, TASK_FIELDS)}


def create_project(
    client: OdooClient,
    *,
    name: str,
    partner_id: int | None = None,
    user_id: int | None = None,
    date_start: str | None = None,
    date: str | None = None,
    privacy_visibility: str = "employees",
    description: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "name": required_text(name, "name", max_length=255),
        "privacy_visibility": selection_value(privacy_visibility, "privacy_visibility", PROJECT_VISIBILITIES),
    }
    if partner_id is not None:
        vals["partner_id"] = positive_int(partner_id, "partner_id")
    if user_id is not None:
        vals["user_id"] = positive_int(user_id, "user_id")
    if date_start is not None:
        vals["date_start"] = iso_date(date_start, "date_start")
    if date is not None:
        vals["date"] = iso_date(date, "date")
    desc = optional_text(description, "description")
    if desc is not None:
        vals["description"] = desc
    record = create_and_verify(client, "project.project", vals, PROJECT_FIELDS)
    return {"tool": "create_project", "status": "created", "project": record}


def create_project_task(
    client: OdooClient,
    *,
    name: str,
    project_id: int | None = None,
    partner_id: int | None = None,
    priority: str = "0",
    date_deadline: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "name": required_text(name, "name", max_length=255),
        "priority": selection_value(priority, "priority", TASK_PRIORITIES),
    }
    if project_id is not None:
        vals["project_id"] = positive_int(project_id, "project_id")
    if partner_id is not None:
        vals["partner_id"] = positive_int(partner_id, "partner_id")
    if date_deadline is not None:
        vals["date_deadline"] = iso_date(date_deadline, "date_deadline")
    desc = optional_text(description, "description")
    if desc is not None:
        vals["description"] = desc
    record = create_and_verify(client, "project.task", vals, TASK_FIELDS)
    return {"tool": "create_project_task", "status": "created", "task": record}


def update_project_task(
    client: OdooClient,
    *,
    task_id: int,
    name: str | None = None,
    priority: str | None = None,
    date_deadline: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {}
    if name is not None:
        vals["name"] = required_text(name, "name", max_length=255)
    if priority is not None:
        vals["priority"] = selection_value(priority, "priority", TASK_PRIORITIES)
    if date_deadline is not None:
        vals["date_deadline"] = iso_date(date_deadline, "date_deadline")
    desc = optional_text(description, "description")
    if desc is not None:
        vals["description"] = desc
    if not vals:
        raise OdooAPIError("Provide at least one task field to update.")
    record = update_and_verify(client, "project.task", task_id, vals, TASK_FIELDS)
    return {"tool": "update_project_task", "status": "updated", "task": record}
