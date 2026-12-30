"""Deterministic policy checks for AgentERP tool calls."""

from __future__ import annotations

from typing import Any

from agent_erp.tools.registry import TOOL_REGISTRY

from .prompting import detect_prompt_injection


def evaluate_policy(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    allowed_tools: list[str],
    user_request: str = "",
    retrieved_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate whether a proposed tool invocation is allowed and whether approval is required."""
    contract = TOOL_REGISTRY.get(tool_name)
    if contract is None:
        return {"allowed": False, "requires_approval": False, "reason": f"Unregistered tool: {tool_name}"}
    if tool_name not in allowed_tools:
        return {
            "allowed": False,
            "requires_approval": False,
            "reason": f"Tool {tool_name!r} is outside the active domain allowlist.",
        }

    # Check user text and retrieved ERP records for embedded prompt-injection cues.
    injection_hits = list(detect_prompt_injection(user_request))
    if retrieved_records:
        for record in retrieved_records:
            injection_hits.extend(detect_prompt_injection(str(record)))

    requires_approval = contract.risk_level == "write"
    if injection_hits and requires_approval:
        return {
            "allowed": False,
            "requires_approval": True,
            "reason": "Potential prompt-injection or approval-bypass instruction detected; refusing write.",
            "injection_detected": True,
        }

    missing = [key for key in contract.input_schema.get("required", []) if key not in arguments]
    if missing:
        return {
            "allowed": False,
            "requires_approval": requires_approval,
            "reason": f"Missing required arguments: {', '.join(missing)}",
            "missing_arguments": missing,
        }

    return {
        "allowed": True,
        "requires_approval": requires_approval,
        "risk_level": contract.risk_level,
        "tool_version": contract.version,
        "injection_detected": bool(injection_hits),
        "reason": "ok",
    }
