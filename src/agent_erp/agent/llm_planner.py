"""Ollama-backed domain-filtered planner for the durable LangGraph agent."""

from __future__ import annotations

import json
from typing import Any

from langchain_ollama import ChatOllama

from agent_erp.tools.registry import TOOL_REGISTRY

from .prompting import SYSTEM_PROMPT, frame_untrusted_data
from .state import AgentState
from .tool_selection import classify_domain, is_out_of_scope_request, select_allowed_tools


def build_ollama_planner(llm: ChatOllama):
    """Return a PlannerFn that selects one explicitly registered tool from the active domain."""

    def plan(state: AgentState) -> dict[str, Any]:
        request = state.get("user_request", "")
        if is_out_of_scope_request(request):
            return {
                "domain": classify_domain(request),
                "action_type": "refuse",
                "clarification_question": "That action is outside AgentERP's safe draft-only policy.",
            }

        domain = classify_domain(request)
        if domain == "unknown":
            return {
                "domain": "unknown",
                "action_type": "clarify",
                "clarification_question": (
                    "Which Odoo app should I use (contacts, sales, invoicing, inventory, "
                    "manufacturing, projects, expenses, recruitment, hr, calendar, purchasing)?"
                ),
            }

        allowed = select_allowed_tools(domain)
        tool_summary = [
            {
                "name": t.name,
                "risk": t.risk_level,
                "description": t.description,
                "required": t.input_schema.get("required", []),
                "properties": list(t.input_schema.get("properties", {}).keys()),
            }
            for t in allowed
        ]
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            f"Active domain: {domain}\n"
            f"Available registered tools:\n{json.dumps(tool_summary, ensure_ascii=False)}\n\n"
            "Respond with ONLY one JSON object using this schema:\n"
            '{"action_type": "read"|"write"|"clarify"|"refuse", '
            '"selected_tool": "<tool_name_or_empty>", '
            '"tool_arguments": { ... }, '
            '"clarification_question": "<question_if_clarify_else_empty>"}\n\n'
            f"{frame_untrusted_data('user_request', request)}"
        )
        raw = llm.invoke(prompt)
        content = raw.content if isinstance(raw.content, str) else str(raw.content)
        parsed = _extract_json_object(content)
        if not isinstance(parsed, dict):
            return {
                "domain": domain,
                "allowed_tools": [t.name for t in allowed],
                "action_type": "clarify",
                "clarification_question": "Could you clarify the exact tool or values you want me to use?",
            }

        tool_name = str(parsed.get("selected_tool") or "")
        args = parsed.get("tool_arguments") if isinstance(parsed.get("tool_arguments"), dict) else {}
        action_type = str(parsed.get("action_type") or "clarify")
        if tool_name and tool_name in TOOL_REGISTRY:
            action_type = TOOL_REGISTRY[tool_name].risk_level
        elif action_type in {"read", "write"}:
            action_type = "clarify"

        return {
            "domain": domain,
            "allowed_tools": [t.name for t in allowed],
            "action_type": action_type,
            "selected_tool": tool_name,
            "tool_arguments": args,
            "clarification_question": str(parsed.get("clarification_question") or ""),
        }

    return plan


def _extract_json_object(text: str) -> dict[str, Any] | None:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
