"""Track where proposed write argument values came from — strictly in code, never via the LLM."""

from __future__ import annotations

import re
from typing import Any

from .prompting import detect_prompt_injection


def _normalize_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip().lower()


def _contains_value(haystack: str, needle: str, is_numeric: bool) -> bool:
    if not needle:
        return False
    if is_numeric:
        return re.search(rf"(?<![0-9.]){re.escape(needle)}(?![0-9.])", haystack) is not None
    return needle in haystack


def _flatten_args(arguments: dict[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    items: list[tuple[str, Any]] = []
    for key, value in arguments.items():
        if key == "approval_token":
            continue
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            items.extend(_flatten_args(value, path))
        elif isinstance(value, list):
            for idx, entry in enumerate(value):
                if isinstance(entry, dict):
                    items.extend(_flatten_args(entry, f"{path}[{idx}]"))
                else:
                    items.append((f"{path}[{idx}]", entry))
        else:
            items.append((path, value))
    return items


def _iter_records(result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    found: list[dict[str, Any]] = []
    for key, value in result.items():
        if key in {"tool", "status", "operation_key"}:
            continue
        if isinstance(value, dict):
            found.append(value)
        elif isinstance(value, list):
            found.extend(item for item in value if isinstance(item, dict))
    return found


def _record_contains_value(record: dict[str, Any], needle: str, is_numeric: bool) -> bool:
    for val in record.values():
        if isinstance(val, list):
            for item in val:
                norm = _normalize_scalar(item)
                if _contains_value(norm, needle, is_numeric):
                    return True
        elif isinstance(val, dict):
            if _record_contains_value(val, needle, is_numeric):
                return True
        elif val is not None and val is not False:
            norm = _normalize_scalar(val)
            if _contains_value(norm, needle, is_numeric):
                return True
    return False


def _find_in_observations(observations: list[dict[str, Any]], needle: str, is_numeric: bool) -> str | None:
    for obs in observations:
        tool = str(obs.get("tool") or "tool")
        for record in _iter_records(obs.get("result")):
            if _record_contains_value(record, needle, is_numeric):
                rec_id = record.get("id")
                if rec_id is not None:
                    return f"tool result ({tool} #{rec_id})"
                return f"tool result ({tool})"
    return None


def label_argument_provenance(
    arguments: dict[str, Any],
    *,
    user_request: str,
    observations: list[dict[str, Any]] | None = None,
    history: list[dict[str, str]] | None = None,
) -> dict[str, str]:
    """Label each argument value in code: user message, tool result, earlier conversation, or not found."""
    user_norm = (user_request or "").lower()
    history_norm = " ".join(m.get("content", "") for m in (history or [])).lower()
    obs_list = observations or []

    labels: dict[str, str] = {}
    for path, value in _flatten_args(arguments):
        if value is None:
            continue
        is_numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
        needle = _normalize_scalar(value)
        if _contains_value(user_norm, needle, is_numeric):
            labels[path] = "user message"
            continue
        tool_hit = _find_in_observations(obs_list, needle, is_numeric)
        if tool_hit is not None:
            labels[path] = tool_hit
            continue
        if _contains_value(history_norm, needle, is_numeric):
            labels[path] = "earlier conversation"
            continue
        labels[path] = "not found"
    return labels


def collect_record_warnings(observations: list[dict[str, Any]] | None) -> list[str]:
    """Collect prompt-injection warnings found in retrieved ERP records (warning only, never blocks)."""
    warnings: list[str] = []
    for obs in observations or []:
        tool = str(obs.get("tool") or "tool")
        for record in _iter_records(obs.get("result")):
            hits = detect_prompt_injection(str(record))
            if hits:
                rec_id = record.get("id")
                ref = f"{tool} #{rec_id}" if rec_id is not None else tool
                unique = ", ".join(dict.fromkeys(hits))
                warnings.append(f"Suspicious text in {ref}: {unique}")
    return warnings
