"""Typed LangGraph workflow state for AgentERP."""

from __future__ import annotations

from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    execution_id: str
    requesting_user_id: str
    channel: str
    user_request: str
    intent: str
    domain: str
    action_type: str  # "read" | "write" | "clarify" | "refuse"
    selected_tool: str
    tool_arguments: dict[str, Any]
    allowed_tools: list[str]
    clarification_question: str
    retrieved_records: list[dict[str, Any]]
    proposal: dict[str, Any]
    policy_result: dict[str, Any]
    approval_request_id: str
    approval_status: str
    operation_key: str
    preconditions: dict[str, Any]
    erp_result: dict[str, Any]
    verification_result: dict[str, Any]
    response: str
    error: str
    error_type: str
    outcome: str  # "SUCCEEDED" | "FAILED" | "UNKNOWN" | "VOIDED" | "CANCELLED"
