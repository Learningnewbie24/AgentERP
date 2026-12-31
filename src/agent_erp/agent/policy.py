"""Deterministic policy checks for AgentERP tool calls (static or dynamically discovered via MCP)."""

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
    requires_approval_override: bool | None = None,
    required_arguments_override: list[str] | None = None,
    tool_version_override: str | None = None,
) -> dict[str, Any]:
    """Validate whether a proposed tool invocation is allowed and whether approval is required.

    Matches inside `retrieved_records` are recorded as warnings for the approval card and do NOT
    block legitimate writes — every write still requires explicit human approval.
    """
    contract = TOOL_REGISTRY.get(tool_name)
    if contract is None and requires_approval_override is None:
        return {"allowed": False, "requires_approval": False, "reason": f"Unregistered tool: {tool_name}"}
    if tool_name not in allowed_tools:
        return {
            "allowed": False,
            "requires_approval": False,
            "reason": f"Tool {tool_name!r} is outside the active domain allowlist.",
        }

    user_hits = detect_prompt_injection(user_request)
    warnings: list[str] = []
    if retrieved_records:
        for idx, record in enumerate(retrieved_records, start=1):
            rec_hits = detect_prompt_injection(str(record))
            if rec_hits:
                tool_label = str(record.get("tool") or f"record {idx}") if isinstance(record, dict) else f"record {idx}"
                warnings.append(f"Suspicious text in {tool_label}: {', '.join(dict.fromkeys(rec_hits))}")

    if requires_approval_override is not None:
        requires_approval = requires_approval_override
    else:
        assert contract is not None
        requires_approval = contract.risk_level == "write"

    # Only explicit bypass attempts in the user's own instruction are blocked here.
    # Matches in retrieved ERP records are surfaced as warnings on the approval card instead.
    if user_hits and requires_approval:
        return {
            "allowed": False,
            "requires_approval": True,
            "reason": "Potential prompt-injection or approval-bypass instruction detected; refusing write.",
            "injection_detected": True,
            "warnings": warnings,
        }

    required_fields = (
        required_arguments_override
        if required_arguments_override is not None
        else (contract.input_schema.get("required", []) if contract is not None else [])
    )
    missing = [key for key in required_fields if key not in arguments]
    if missing:
        return {
            "allowed": False,
            "requires_approval": requires_approval,
            "reason": f"Missing required arguments: {', '.join(missing)}",
            "missing_arguments": missing,
            "warnings": warnings,
        }

    return {
        "allowed": True,
        "requires_approval": requires_approval,
        "risk_level": "write" if requires_approval else "read",
        "tool_version": tool_version_override or (contract.version if contract is not None else "1.0.0"),
        "injection_detected": bool(user_hits or warnings),
        "warnings": warnings,
        "reason": "ok",
    }
