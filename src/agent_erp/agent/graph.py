"""Modular durable LangGraph workflow for AgentERP."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from agent_erp.integrations.odoo.client import OdooTimeoutError, OdooUnknownOutcomeError, OdooVerificationError
from agent_erp.tools.registry import TOOL_REGISTRY

from .policy import evaluate_policy
from .prompting import frame_untrusted_data
from .state import AgentState
from .tool_selection import classify_domain, is_out_of_scope_request, is_write_request, select_allowed_tools

PlannerFn = Callable[[AgentState], dict[str, Any]]
ReadToolFn = Callable[[str, dict[str, Any]], dict[str, Any]]
WriteToolFn = Callable[[str, dict[str, Any], str], dict[str, Any]]
PreconditionFn = Callable[[AgentState], dict[str, Any]]
ApprovalCreatorFn = Callable[[AgentState], dict[str, Any]]
VerifierFn = Callable[[str, dict[str, Any]], dict[str, Any]]


def _default_planner(state: AgentState) -> dict[str, Any]:
    """Deterministic fallback planner used when no LLM planner is injected."""
    domain = classify_domain(state.get("user_request", ""))
    if is_out_of_scope_request(state.get("user_request", "")):
        return {
            "domain": domain,
            "action_type": "refuse",
            "clarification_question": "That action is outside AgentERP's safe draft-only policy.",
        }
    if domain == "unknown":
        return {
            "domain": "unknown",
            "action_type": "clarify",
            "clarification_question": "Which Odoo app or record would you like to inspect or prepare?",
        }
    allowed = select_allowed_tools(domain)
    if state.get("selected_tool"):
        contract = TOOL_REGISTRY.get(state["selected_tool"])
        return {
            "domain": domain,
            "allowed_tools": [t.name for t in allowed],
            "action_type": contract.risk_level if contract else "refuse",
            "selected_tool": state["selected_tool"],
            "tool_arguments": state.get("tool_arguments", {}),
        }
    if is_write_request(state.get("user_request", "")):
        return {
            "domain": domain,
            "allowed_tools": [t.name for t in allowed],
            "action_type": "clarify",
            "clarification_question": (
                f"Please specify the exact {domain} tool and required arguments for this write request."
            ),
        }
    read_tools = [t.name for t in allowed if t.risk_level == "read"]
    return {
        "domain": domain,
        "allowed_tools": [t.name for t in allowed],
        "action_type": "read" if read_tools else "clarify",
        "selected_tool": read_tools[0] if read_tools else "",
        "tool_arguments": state.get("tool_arguments", {}),
    }


def build_agent_graph(
    *,
    read_tool: ReadToolFn,
    write_tool: WriteToolFn,
    create_approval: ApprovalCreatorFn,
    recheck_preconditions: PreconditionFn | None = None,
    verify_result: VerifierFn | None = None,
    planner: PlannerFn | None = None,
    checkpointer: Any = None,
    requires_approval_override: bool | None = None,
    required_arguments_override: list[str] | None = None,
    tool_version_override: str | None = None,
):
    """Compile the modular LangGraph workflow with durable interrupt/resume."""
    plan_fn = planner or _default_planner
    recheck_fn = recheck_preconditions or (lambda _state: {"ok": True})
    verify_fn = verify_result or (lambda _tool, result: {"verified": True, "result": result})

    def analyze_intent(state: AgentState) -> dict[str, Any]:
        planned = plan_fn(state)
        domain = planned.get("domain") or classify_domain(state.get("user_request", ""))
        allowed_tools = planned.get("allowed_tools") or [t.name for t in select_allowed_tools(domain)]
        return {
            **planned,
            "domain": domain,
            "allowed_tools": allowed_tools,
            "intent": f"{domain}:{planned.get('action_type', 'clarify')}",
        }

    def route_after_intent(state: AgentState) -> str:
        action_type = state.get("action_type", "clarify")
        if action_type == "refuse":
            return "respond"
        if action_type == "clarify":
            return "clarify"
        if action_type == "read":
            return "policy_check"
        if action_type == "write":
            return "policy_check"
        return "clarify"

    def clarify(state: AgentState) -> dict[str, Any]:
        question = state.get("clarification_question") or "Please provide the missing details to proceed."
        return {"response": question}

    def policy_check(state: AgentState) -> dict[str, Any]:
        policy = evaluate_policy(
            tool_name=state.get("selected_tool", ""),
            arguments=state.get("tool_arguments", {}),
            allowed_tools=state.get("allowed_tools", []),
            user_request=state.get("user_request", ""),
            retrieved_records=state.get("retrieved_records"),
            requires_approval_override=requires_approval_override,
            required_arguments_override=required_arguments_override,
            tool_version_override=tool_version_override,
        )
        return {"policy_result": policy}

    def route_after_policy(state: AgentState) -> str:
        policy = state.get("policy_result", {})
        if not policy.get("allowed"):
            return "respond"
        if policy.get("requires_approval"):
            return "create_approval"
        return "retrieve"

    def retrieve(state: AgentState) -> dict[str, Any]:
        tool_name = state["selected_tool"]
        args = state.get("tool_arguments", {})
        try:
            result = read_tool(tool_name, args)
            return {"erp_result": result, "verification_result": {"verified": True}}
        except Exception as error:
            return {"error": str(error)}

    def request_approval(state: AgentState) -> dict[str, Any]:
        created = create_approval(state)
        return {
            "approval_request_id": created["approval_id"],
            "approval_status": created.get("status", "PENDING"),
            "operation_key": created.get("operation_key", ""),
        }

    def await_approval(state: AgentState) -> dict[str, Any]:
        preconditions = dict(state.get("preconditions") or {})
        policy_warnings = list((state.get("policy_result") or {}).get("warnings") or [])
        if policy_warnings:
            existing = list(preconditions.get("warnings") or [])
            preconditions["warnings"] = list(dict.fromkeys(existing + policy_warnings))
        decision = interrupt(
            {
                "type": "approval_required",
                "execution_id": state.get("execution_id"),
                "approval_id": state.get("approval_request_id"),
                "tool_name": state.get("selected_tool"),
                "arguments": state.get("tool_arguments", {}),
                "preconditions": preconditions,
            }
        )
        status = str(decision.get("status", "REJECTED")) if isinstance(decision, dict) else "REJECTED"
        token = str(decision.get("approval_token", "")) if isinstance(decision, dict) else ""
        update: dict[str, Any] = {
            "approval_status": status,
            "proposal": {**(state.get("proposal") or {}), "_has_token": bool(token)},
            "erp_result": {"_pending_token": token} if token else {},
        }
        if status != "APPROVED":
            update["outcome"] = "CANCELLED"
        return update

    def route_after_approval(state: AgentState) -> str:
        if state.get("approval_status") == "APPROVED":
            return "recheck_preconditions"
        return "respond"

    def check_preconditions(state: AgentState) -> dict[str, Any]:
        recheck = recheck_fn(state)
        if not recheck.get("ok"):
            return {
                "approval_status": "VOIDED",
                "outcome": "VOIDED",
                "error_type": "PreconditionFailed",
                "error": recheck.get("reason", "Business preconditions changed before write."),
            }
        return {"preconditions": {**(state.get("preconditions") or {}), "rechecked": True}}

    def route_after_preconditions(state: AgentState) -> str:
        if state.get("error"):
            return "respond"
        return "execute_write"

    def execute_write(state: AgentState) -> dict[str, Any]:
        # Guard against replaying a write that already succeeded on an earlier run.
        existing = state.get("erp_result") or {}
        if existing.get("status") in {"created", "updated", "existing"}:
            return {"outcome": "SUCCEEDED"}
        token = str(existing.get("_pending_token", ""))
        tool_name = state["selected_tool"]
        args = state.get("tool_arguments", {})
        try:
            result = write_tool(tool_name, args, token)
            verified = verify_fn(tool_name, result)
            return {"erp_result": result, "verification_result": verified, "outcome": "SUCCEEDED"}
        except (TimeoutError, OdooTimeoutError, OdooUnknownOutcomeError, OdooVerificationError) as error:
            return {"error": str(error), "error_type": type(error).__name__, "outcome": "UNKNOWN"}
        except Exception as error:
            return {"error": str(error), "error_type": type(error).__name__, "outcome": "FAILED"}

    def respond(state: AgentState) -> dict[str, Any]:
        if state.get("action_type") == "refuse":
            return {"response": state.get("clarification_question") or "Request refused by policy."}
        policy = state.get("policy_result", {})
        if policy and not policy.get("allowed"):
            return {"response": f"Blocked by policy: {policy.get('reason')}"}
        if state.get("error"):
            return {"response": f"Operation did not complete: {state['error']}"}
        if state.get("approval_status") in {"REJECTED", "EXPIRED", "VOIDED", "CANCELLED"}:
            return {"response": f"Write was not executed because approval is {state['approval_status']}."}
        if state.get("erp_result"):
            framed = frame_untrusted_data(state.get("selected_tool", "erp"), state["erp_result"])
            return {"response": f"Completed {state.get('selected_tool')}.\n{framed}"}
        return {"response": state.get("response") or "No action taken."}

    graph = StateGraph(AgentState)
    graph.add_node("analyze_intent", analyze_intent)
    graph.add_node("clarify", clarify)
    graph.add_node("policy_check", policy_check)
    graph.add_node("retrieve", retrieve)
    graph.add_node("create_approval", request_approval)
    graph.add_node("await_approval", await_approval)
    graph.add_node("recheck_preconditions", check_preconditions)
    graph.add_node("execute_write", execute_write)
    graph.add_node("respond", respond)

    graph.add_edge(START, "analyze_intent")
    graph.add_conditional_edges(
        "analyze_intent",
        route_after_intent,
        {"clarify": "clarify", "policy_check": "policy_check", "respond": "respond"},
    )
    graph.add_edge("clarify", END)
    graph.add_conditional_edges(
        "policy_check",
        route_after_policy,
        {"retrieve": "retrieve", "create_approval": "create_approval", "respond": "respond"},
    )
    graph.add_edge("retrieve", "respond")
    graph.add_edge("create_approval", "await_approval")
    graph.add_conditional_edges(
        "await_approval",
        route_after_approval,
        {"recheck_preconditions": "recheck_preconditions", "respond": "respond"},
    )
    graph.add_conditional_edges(
        "recheck_preconditions",
        route_after_preconditions,
        {"execute_write": "execute_write", "respond": "respond"},
    )
    graph.add_edge("execute_write", "respond")
    graph.add_edge("respond", END)

    return graph.compile(checkpointer=checkpointer)
