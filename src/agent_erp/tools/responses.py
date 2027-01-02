"""Standardized tool response and error envelopes preserving existing domain keys."""

from __future__ import annotations

from typing import Any

from agent_erp.errors import ErrorInfo

_ENVELOPE_SKIP_KEYS = frozenset({"tool", "status", "operation_key", "ok", "meta", "error"})


def _primary_list(result: dict[str, Any]) -> list[Any] | None:
    for key, value in result.items():
        if key in _ENVELOPE_SKIP_KEYS:
            continue
        if isinstance(value, list):
            return value
    return None


def standardize_tool_response(
    tool_name: str,
    result: dict[str, Any],
    *,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach consistent `ok`, `tool`, and `meta` fields while keeping domain keys intact."""
    out = dict(result)
    out.setdefault("tool", tool_name)
    out["ok"] = True

    existing_meta = out.get("meta")
    meta: dict[str, Any] = dict(existing_meta) if isinstance(existing_meta, dict) else {}
    rows = _primary_list(out)
    if rows is not None:
        count = len(rows)
        meta.setdefault("count", count)
        if arguments:
            if isinstance(arguments.get("limit"), int):
                meta.setdefault("limit", arguments["limit"])
            if isinstance(arguments.get("offset"), int):
                meta.setdefault("offset", arguments["offset"])
            if isinstance(arguments.get("order"), str) and arguments["order"].strip():
                meta.setdefault("order", arguments["order"].strip())
        if "has_more" not in meta and isinstance(meta.get("limit"), int):
            meta["has_more"] = count >= meta["limit"]
    elif "status" in out:
        meta.setdefault("status", out["status"])
    out["meta"] = meta
    return out


def standardize_error_response(tool_name: str, info: ErrorInfo) -> dict[str, Any]:
    """Build a uniform structured error payload for agent observations and MCP errors."""
    return {
        "ok": False,
        "tool": tool_name,
        "error": info.to_dict(),
    }
