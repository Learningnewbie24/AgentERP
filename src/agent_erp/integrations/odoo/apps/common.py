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
MAX_TEXT_LENGTH = 5000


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


def search_read(
    client: OdooClient,
    model: str,
    *,
    domain: list[Any],
    fields: list[str],
    limit: int = 20,
    order: str | None = None,
) -> list[dict[str, Any]]:
    payload: dict[str, Any] = {
        "domain": domain,
        "fields": fields,
        "limit": bounded_limit(limit),
        "offset": 0,
    }
    if order:
        payload["order"] = order
    rows = client.call(model, "search_read", payload)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise OdooAPIError(f"Odoo returned malformed {model} records.")
    return rows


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
