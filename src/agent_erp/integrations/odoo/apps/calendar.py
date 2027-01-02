"""Calendar (calendar.event) read and write tools for Odoo 20."""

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
    selection_value,
    update_and_verify,
)

PRIVACY_OPTIONS = ("public", "private", "confidential", "members_only")
SHOW_AS_OPTIONS = ("free", "busy")
EVENT_FIELDS = [
    "id",
    "name",
    "start",
    "stop",
    "allday",
    "location",
    "description",
    "partner_ids",
    "user_id",
    "privacy",
    "show_as",
]


def search_calendar_events(
    client: OdooClient,
    *,
    query: str = "",
    start_after: str | None = None,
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
    if start_after is not None:
        domain.append(["start", ">=", iso_datetime(start_after, "start_after")])
    rows, meta = search_read_page(
        client,
        "calendar.event",
        domain=domain,
        allowed_fields=EVENT_FIELDS,
        limit=limit,
        offset=offset,
        order=order,
        default_order="start asc",
        fields=fields,
        filters=filters,
        date_field="start",
        date_from=date_from,
        date_to=date_to,
        date_is_datetime=True,
    )
    return {"tool": "search_calendar_events", "events": rows, "meta": meta}


def get_calendar_event(client: OdooClient, *, event_id: int) -> dict[str, Any]:
    return {"tool": "get_calendar_event", "event": read_one(client, "calendar.event", event_id, EVENT_FIELDS)}


def create_calendar_event(
    client: OdooClient,
    *,
    name: str,
    start: str,
    stop: str,
    allday: bool = False,
    location: str | None = None,
    description: str | None = None,
    partner_ids: list[int] | None = None,
    privacy: str = "confidential",
    show_as: str = "busy",
) -> dict[str, Any]:
    vals: dict[str, Any] = {
        "name": required_text(name, "name", max_length=255),
        "start": iso_datetime(start, "start"),
        "stop": iso_datetime(stop, "stop"),
        "allday": bool(allday),
        "privacy": selection_value(privacy, "privacy", PRIVACY_OPTIONS),
        "show_as": selection_value(show_as, "show_as", SHOW_AS_OPTIONS),
    }
    loc = optional_text(location, "location", max_length=255)
    if loc is not None:
        vals["location"] = loc
    desc = optional_text(description, "description")
    if desc is not None:
        vals["description"] = desc
    if partner_ids is not None:
        if not isinstance(partner_ids, list) or len(partner_ids) > 50:
            raise OdooAPIError("partner_ids must be a list of up to 50 integers.")
        vals["partner_ids"] = [(6, 0, [positive_int(pid, "partner_id") for pid in partner_ids])]
    record = create_and_verify(client, "calendar.event", vals, EVENT_FIELDS)
    return {"tool": "create_calendar_event", "status": "created", "event": record}


def update_calendar_event(
    client: OdooClient,
    *,
    event_id: int,
    name: str | None = None,
    start: str | None = None,
    stop: str | None = None,
    location: str | None = None,
    description: str | None = None,
    show_as: str | None = None,
) -> dict[str, Any]:
    vals: dict[str, Any] = {}
    if name is not None:
        vals["name"] = required_text(name, "name", max_length=255)
    if start is not None:
        vals["start"] = iso_datetime(start, "start")
    if stop is not None:
        vals["stop"] = iso_datetime(stop, "stop")
    if location is not None:
        vals["location"] = optional_text(location, "location", max_length=255)
    if description is not None:
        vals["description"] = optional_text(description, "description")
    if show_as is not None:
        vals["show_as"] = selection_value(show_as, "show_as", SHOW_AS_OPTIONS)
    if not vals:
        raise OdooAPIError("Provide at least one field to update on the calendar event.")
    record = update_and_verify(client, "calendar.event", event_id, vals, EVENT_FIELDS)
    return {"tool": "update_calendar_event", "status": "updated", "event": record}
