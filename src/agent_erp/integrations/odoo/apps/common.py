"""Shared validation and internal Odoo JSON-2 helpers for explicit app tools."""

from __future__ import annotations

import math
import re
from typing import Any

from agent_erp.integrations.odoo.client import (
    OdooAPIError,
    OdooClient,
    OdooRecordNotFoundError,
    OdooVerificationError,
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$")
MAX_LIMIT = 50
MAX_OFFSET = 10_000
MAX_FILTERS = 10
MAX_TEXT_LENGTH = 5000
SEARCH_OPERATORS = ("=", "!=", "<", "<=", ">", ">=", "ilike", "not ilike", "in", "not in")


def positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise OdooAPIError(f"{field_name} must be a positive integer.")
    return value


def bounded_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise OdooAPIError(f"limit must be an integer from 1 to {MAX_LIMIT}.")
    return limit


def required_text(value: Any, field_name: str, *, max_length: int = MAX_TEXT_LENGTH) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OdooAPIError(f"{field_name} must be a non-empty string.")
    text = value.strip()
    if len(text) > max_length:
        raise OdooAPIError(f"{field_name} exceeds maximum length of {max_length}.")
    return text


def optional_text(value: Any, field_name: str, *, max_length: int = MAX_TEXT_LENGTH) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise OdooAPIError(f"{field_name} must be a string.")
    text = value.strip()
    if len(text) > max_length:
        raise OdooAPIError(f"{field_name} exceeds maximum length of {max_length}.")
    return text


def positive_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OdooAPIError(f"{field_name} must be a positive number.")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise OdooAPIError(f"{field_name} must be a positive finite number.")
    return number


def non_negative_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OdooAPIError(f"{field_name} must be a non-negative number.")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise OdooAPIError(f"{field_name} must be a non-negative finite number.")
    return number


def iso_date(value: Any, field_name: str) -> str:
    text = required_text(value, field_name, max_length=32)
    if not _ISO_DATE_RE.match(text):
        raise OdooAPIError(f"{field_name} must use YYYY-MM-DD format.")
    return text


def iso_datetime(value: Any, field_name: str) -> str:
    text = required_text(value, field_name, max_length=32)
    if not _ISO_DATETIME_RE.match(text):
        raise OdooAPIError(f"{field_name} must use YYYY-MM-DD HH:MM:SS format.")
    return text.replace("T", " ")


def selection_value(value: Any, field_name: str, allowed: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise OdooAPIError(f"{field_name} must be one of: {', '.join(allowed)}.")
    return value


def bounded_offset(offset: Any) -> int:
    if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= MAX_OFFSET:
        raise OdooAPIError(f"offset must be an integer from 0 to {MAX_OFFSET}.")
    return offset


def validate_order(order: str | None, allowed_fields: list[str] | tuple[str, ...]) -> str | None:
    if order is None or not order.strip():
        return None
    allowed = set(allowed_fields)
    parts: list[str] = []
    for raw_part in order.split(","):
        tokens = raw_part.strip().split()
        if not tokens or len(tokens) > 2:
            raise OdooAPIError(f"Invalid sort clause {raw_part!r}; expected '<field> [asc|desc]'.")
        field_name = tokens[0]
        if field_name not in allowed:
            raise OdooAPIError(f"Field {field_name!r} is not sortable. Allowed fields: {', '.join(sorted(allowed))}.")
        direction = tokens[1].lower() if len(tokens) == 2 else "asc"
        if direction not in {"asc", "desc"}:
            raise OdooAPIError(f"Invalid sort direction {direction!r}; use 'asc' or 'desc'.")
        parts.append(f"{field_name} {direction}")
    return ", ".join(parts)


def validate_selected_fields(
    selected_fields: list[str] | None,
    allowed_fields: list[str] | tuple[str, ...],
) -> list[str]:
    if not selected_fields:
        return list(allowed_fields)
    if not isinstance(selected_fields, list) or len(selected_fields) > len(allowed_fields):
        raise OdooAPIError("fields must be a list of allowed field names.")
    allowed = set(allowed_fields)
    invalid = [f for f in selected_fields if not isinstance(f, str) or f not in allowed]
    if invalid:
        raise OdooAPIError(
            f"Unsupported field(s): {', '.join(str(f) for f in invalid)}. Allowed: {', '.join(sorted(allowed))}."
        )
    deduped = list(dict.fromkeys(selected_fields))
    if "id" in allowed and "id" not in deduped:
        deduped.insert(0, "id")
    return deduped


def validate_extra_filters(
    filters: list[dict[str, Any]] | None,
    allowed_fields: list[str] | tuple[str, ...],
) -> list[list[Any]]:
    if not filters:
        return []
    if not isinstance(filters, list) or len(filters) > MAX_FILTERS:
        raise OdooAPIError(f"filters must be a list of at most {MAX_FILTERS} filter objects.")
    allowed = set(allowed_fields)
    clauses: list[list[Any]] = []
    for item in filters:
        if not isinstance(item, dict):
            raise OdooAPIError("Each filter must be an object with 'field', 'op', and 'value'.")
        field_name = item.get("field")
        op = item.get("op", "=")
        if not isinstance(field_name, str) or field_name not in allowed:
            raise OdooAPIError(f"Filter field {field_name!r} is not allowed. Allowed: {', '.join(sorted(allowed))}.")
        if not isinstance(op, str) or op not in SEARCH_OPERATORS:
            raise OdooAPIError(f"Filter operator {op!r} is not allowed. Allowed: {', '.join(SEARCH_OPERATORS)}.")
        value = item.get("value")
        if op in {"in", "not in"} and not isinstance(value, list):
            raise OdooAPIError(f"Filter operator {op!r} requires a list value.")
        clauses.append([field_name, op, value])
    return clauses


def apply_date_range(
    domain: list[Any],
    *,
    date_field: str | None,
    date_from: str | None = None,
    date_to: str | None = None,
    is_datetime: bool = False,
) -> None:
    if date_from is None and date_to is None:
        return
    if not date_field:
        raise OdooAPIError("Date range filtering is not supported for this search tool.")
    parser = iso_datetime if is_datetime else iso_date
    if date_from is not None:
        domain.append([date_field, ">=", parser(date_from, "date_from")])
    if date_to is not None:
        domain.append([date_field, "<=", parser(date_to, "date_to")])


def search_read(
    client: OdooClient,
    model: str,
    *,
    domain: list[Any],
    fields: list[str],
    limit: int = 20,
    offset: int = 0,
    order: str | None = None,
) -> list[dict[str, Any]]:
    payload: dict[str, Any] = {
        "domain": domain,
        "fields": fields,
        "limit": bounded_limit(limit),
        "offset": bounded_offset(offset),
    }
    if order:
        payload["order"] = order
    rows = client.call(model, "search_read", payload)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise OdooAPIError(f"Odoo returned malformed {model} records.")
    return rows


def search_read_page(
    client: OdooClient,
    model: str,
    *,
    domain: list[Any],
    allowed_fields: list[str] | tuple[str, ...],
    limit: int = 20,
    offset: int = 0,
    order: str | None = None,
    default_order: str | None = None,
    fields: list[str] | None = None,
    filters: list[dict[str, Any]] | None = None,
    date_field: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    date_is_datetime: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run a validated, paginated, sortable, filterable search_read and return `(rows, meta)`."""
    full_domain = list(domain)
    apply_date_range(
        full_domain,
        date_field=date_field,
        date_from=date_from,
        date_to=date_to,
        is_datetime=date_is_datetime,
    )
    full_domain.extend(validate_extra_filters(filters, allowed_fields))
    if not full_domain:
        full_domain = [["id", ">", 0]]

    chosen_fields = validate_selected_fields(fields, allowed_fields)
    chosen_order = validate_order(order, allowed_fields) if order else default_order
    safe_limit = bounded_limit(limit)
    safe_offset = bounded_offset(offset)
    rows = search_read(
        client,
        model,
        domain=full_domain,
        fields=chosen_fields,
        limit=safe_limit,
        offset=safe_offset,
        order=chosen_order,
    )
    meta: dict[str, Any] = {
        "count": len(rows),
        "limit": safe_limit,
        "offset": safe_offset,
        "has_more": len(rows) == safe_limit,
        "fields": chosen_fields,
    }
    if chosen_order:
        meta["order"] = chosen_order
    return rows, meta


def read_one(client: OdooClient, model: str, record_id: int, fields: list[str]) -> dict[str, Any]:
    rid = positive_int(record_id, "record_id")
    rows = client.call(model, "read", {"ids": [rid], "fields": fields})
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise OdooAPIError(f"Odoo returned malformed {model} record data.")
    if not rows:
        raise OdooRecordNotFoundError(f"{model} record {rid} was not found.")
    return rows[0]


def _verify_saved_values(model: str, record: dict[str, Any], requested: dict[str, Any]) -> None:
    """Verify scalar fields requested in create/write actually persisted in Odoo."""
    mismatches: list[str] = []
    for field_name, expected in requested.items():
        if field_name not in record:
            continue
        if isinstance(expected, (list, dict)):
            # Skip one2many/many2many command lists such as (0, 0, {...}) or (6, 0, [...])
            continue
        actual = record.get(field_name)
        if isinstance(actual, list) and actual and isinstance(expected, int):
            # Many2one fields come back as [id, display_name]
            if actual[0] != expected:
                mismatches.append(f"{field_name}: expected {expected!r}, got {actual[0]!r}")
            continue
        if isinstance(expected, float) and isinstance(actual, (int, float)):
            if abs(float(actual) - expected) > 1e-6:
                mismatches.append(f"{field_name}: expected {expected!r}, got {actual!r}")
            continue
        if expected == "" or expected is False:
            # Odoo clears Char/Text fields as False (or "" / None) on read-back.
            if actual not in ("", False, None):
                mismatches.append(f"{field_name}: expected empty, got {actual!r}")
            continue
        if actual != expected:
            mismatches.append(f"{field_name}: expected {expected!r}, got {actual!r}")
    if mismatches:
        raise OdooVerificationError(f"Odoo {model} verification mismatch: " + "; ".join(mismatches))


def create_and_verify(
    client: OdooClient,
    model: str,
    values: dict[str, Any],
    verify_fields: list[str],
    *,
    expected_state: str | None = None,
) -> dict[str, Any]:
    created = client.call(model, "create", {"vals_list": [values]})
    if not isinstance(created, list) or len(created) != 1 or not isinstance(created[0], int):
        raise OdooAPIError(f"Odoo did not return the expected {model} record ID.")
    record = read_one(client, model, created[0], verify_fields)
    if expected_state is not None and record.get("state") != expected_state:
        raise OdooVerificationError(
            f"Odoo created {model} {created[0]} in unexpected state {record.get('state')!r}; "
            f"expected {expected_state!r}."
        )
    _verify_saved_values(model, record, values)
    return record


def update_and_verify(
    client: OdooClient,
    model: str,
    record_id: int,
    values: dict[str, Any],
    verify_fields: list[str],
) -> dict[str, Any]:
    rid = positive_int(record_id, "record_id")
    if not values:
        raise OdooAPIError("At least one field value is required for update.")
    ok = client.call(model, "write", {"ids": [rid], "vals": values})
    if ok is False:
        raise OdooAPIError(f"Odoo rejected update to {model} {rid}.")
    record = read_one(client, model, rid, verify_fields)
    _verify_saved_values(model, record, values)
    return record


def ensure_draft_state(
    client: OdooClient,
    model: str,
    record_id: int,
    allowed_states: tuple[str, ...] = ("draft",),
) -> dict[str, Any]:
    record = read_one(client, model, record_id, ["id", "state"])
    if record.get("state") not in allowed_states:
        raise OdooAPIError(
            f"{model} {record_id} is in state {record.get('state')!r}; only {allowed_states} records may be modified."
        )
    return record
