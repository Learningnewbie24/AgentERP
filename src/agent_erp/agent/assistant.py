"""LLM-first, multi-step conversational Odoo agent with durable approval gating."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

from langchain_ollama import ChatOllama
from langgraph.types import Command
from sqlalchemy.orm import Session, sessionmaker

from agent_erp.approvals.engine import ApprovalEngine
from agent_erp.database.models import Operation, ToolInvocation
from agent_erp.execution.manager import ExecutionManager
from agent_erp.integrations.odoo.client import OdooClient
from agent_erp.mcp.client import AgentERPMCPClient
from agent_erp.security.approval_context import issue_approval_token, operation_key
from agent_erp.tools.executor import execute_tool
from agent_erp.tools.registry import TOOL_REGISTRY, list_domains

from .checkpoints import SQLAlchemyCheckpointSaver
from .conversations import ConversationStore
from .graph import build_agent_graph
from .policy import evaluate_policy
from .prompting import SYSTEM_PROMPT, detect_prompt_injection, frame_untrusted_data
from .state import AgentState
from .tool_selection import is_out_of_scope_request

StepCallback = Callable[[str, str], None]
MAX_READ_STEPS = 5


def _compact_tool_catalog() -> str:
    """Unambiguous menu of all 64 explicit tools grouped by domain for fast local LLM routing."""
    lines: list[str] = []
    for domain in list_domains():
        lines.append(f"[{domain}]")
        for t in TOOL_REGISTRY.values():
            if t.erp_domain != domain:
                continue
            props = list(t.input_schema.get("properties", {}).keys())
            req = set(t.input_schema.get("required", []))
            arg_str = ", ".join(f"{p}*" if p in req else p for p in props)
            mode = "WRITE" if t.risk_level == "write" else "READ"
            lines.append(f"  {t.name} ({mode}): ({arg_str})")
    return "\n".join(lines)


def _normalize_tool_name(raw_name: str) -> str:
    """Strip accidental domain prefixes or [R]/[W] tags added by small local models."""
    name = raw_name.strip().strip("`")
    if ":" in name:
        name = name.split(":", 1)[1].strip()
    for tag in ("[R]", "[W]", "(READ)", "(WRITE)"):
        name = name.replace(tag, "").strip()
    if "(" in name:
        name = name.split("(", 1)[0].strip()
    return name


_TOOL_CATALOG_TEXT = _compact_tool_catalog()


def _extract_json(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        if stripped.lower().startswith("json"):
            stripped = stripped[4:].strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(stripped[start : end + 1])
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _coerce_args(tool_name: str, raw_args: Any) -> dict[str, Any]:
    if not isinstance(raw_args, dict):
        return {}
    contract = TOOL_REGISTRY.get(tool_name)
    if contract is None:
        return {}
    props = contract.input_schema.get("properties", {})
    cleaned: dict[str, Any] = {}
    for key, value in raw_args.items():
        if key not in props or value is None:
            continue
        if isinstance(value, str) and value == "" and key != "query":
            continue
        spec = props[key]
        if spec.get("type") == "integer" and isinstance(value, int) and not isinstance(value, bool):
            if "minimum" in spec and value < spec["minimum"]:
                value = spec["minimum"]
            if "maximum" in spec and value > spec["maximum"]:
                value = spec["maximum"]
        cleaned[key] = value
    return cleaned


class ConversationalAgent:
    """Multi-turn, multi-step Odoo agent backed by PostgreSQL conversations and approvals."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        llm: ChatOllama,
        odoo_client: OdooClient | None = None,
        mcp_client: AgentERPMCPClient | None = None,
        signing_key: str,
        mapped_odoo_identity: str = "odoo-user",
    ) -> None:
        self.session_factory = session_factory
        self.llm = llm
        self.odoo_client = odoo_client
        self.mcp_client = mcp_client
        self.signing_key = signing_key
        self.mapped_odoo_identity = mapped_odoo_identity
        self.conversations = ConversationStore(session_factory)
        self.checkpointer = SQLAlchemyCheckpointSaver(session_factory)

    def _call_read(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.mcp_client is not None:
            res = asyncio.run(self.mcp_client.call_tool(tool_name, {"arguments": arguments}))
            if getattr(res, "is_error", False):
                raise RuntimeError(str(res.content))
            if getattr(res, "structured_content", None) is not None:
                return dict(res.structured_content)
            return _parse_mcp_content(res)
        if self.odoo_client is None:
            raise RuntimeError("Neither MCP client nor Odoo client is configured.")
        return execute_tool(self.odoo_client, tool_name, arguments)

    def _call_write(self, tool_name: str, arguments: dict[str, Any], approval_token: str) -> dict[str, Any]:
        if self.mcp_client is not None:
            payload = (
                {"approval_token": approval_token, **arguments}
                if tool_name == "create_draft_purchase_order"
                else {"approval_token": approval_token, "arguments": arguments}
            )
            res = asyncio.run(self.mcp_client.call_tool(tool_name, payload))
            if getattr(res, "is_error", False):
                raise RuntimeError(str(res.content))
            if getattr(res, "structured_content", None) is not None:
                return dict(res.structured_content)
            return _parse_mcp_content(res)
        if self.odoo_client is None:
            raise RuntimeError("Neither MCP client nor Odoo client is configured.")
        return execute_tool(
            self.odoo_client,
            tool_name,
            arguments,
            signing_key=self.signing_key,
            approval_token=approval_token,
        )

    def _decide_next_step(
        self,
        *,
        user_request: str,
        history: list[dict[str, str]],
        observations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        history_text = "\n".join(f"{m['role'].upper()}: {m['content'][:500]}" for m in history[-8:]) or "(none)"
        compact_obs = _compact_observations_for_llm(observations)
        obs_text = frame_untrusted_data("tool_observations", compact_obs) if compact_obs else "(no tools called yet)"
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            "You are a helpful, natural, multi-step Odoo 20 assistant.\n"
            "Understand typos, abbreviations, and synonyms freely (e.g., 'inven'/'items' -> inventory/products, "
            "'po'/'reorder' -> purchasing, 'bills' -> invoicing, 'staff' -> hr, 'quotes' -> sales).\n"
            "For greetings or general questions, respond directly with action='reply'.\n"
            "When you need data from Odoo, pick action='tool' with ONLY the exact bare tool name "
            "(never include a domain prefix like 'inventory:').\n"
            "For broad requests like 'list all items', 'show all products', 'show sales orders', or 'find COMM', "
            "call the matching search tool IMMEDIATELY (e.g., search_products with query='' or query='COMM') "
            "instead of asking unnecessary clarifying questions.\n"
            "You may call multiple read tools across steps before replying. Once you have enough data, "
            "pick action='reply' with a clear, concise answer.\n"
            "For creating or updating records (mode WRITE), pick action='tool' with the exact required args "
            "(marked with *). If a required arg is missing, ask concisely with action='reply'.\n"
            "NEVER invent IDs. If you don't know a partner/product/employee ID, call a search read tool first.\n\n"
            f"Registered Odoo tools (READ=immediate, WRITE=requires human approval, *=required arg):\n"
            f"{_TOOL_CATALOG_TEXT}\n\n"
            f"Recent conversation:\n{frame_untrusted_data('conversation', history_text)}\n\n"
            f"Tool results so far in this turn:\n{obs_text}\n\n"
            f"Latest user message:\n{frame_untrusted_data('user_request', user_request)}\n\n"
            "Respond with ONLY one JSON object:\n"
            '{"action": "tool"|"reply", "tool": "<exact_tool_name_or_empty>", '
            '"arguments": {}, "message": "<natural_reply_when_action_is_reply>"}'
        )
        raw = self.llm.invoke(prompt)
        content = raw.content if isinstance(raw.content, str) else str(raw.content)
        parsed = _extract_json(content)
        if parsed is None:
            return {
                "action": "reply",
                "tool": "",
                "arguments": {},
                "message": content.strip() or "I didn't catch that.",
            }
        return parsed

    def _summarize_observations(
        self,
        *,
        user_request: str,
        observations: list[dict[str, Any]],
    ) -> str:
        framed_obs = frame_untrusted_data("odoo_results", _compact_observations_for_llm(observations))
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            "Write a clear, concise, friendly answer to the user based strictly on the verified Odoo tool data below. "
            "Do NOT include XML tags, raw JSON, or secret values. "
            "Mention exact counts, names, IDs, or states when helpful. "
            "If zero records were found, say that clearly.\n\n"
            f"User request:\n{frame_untrusted_data('user_request', user_request)}\n\n"
            f"Verified Odoo data:\n{framed_obs}\n"
        )
        raw = self.llm.invoke(prompt)
        return (raw.content if isinstance(raw.content, str) else str(raw.content)).strip()

    def handle_turn(
        self,
        *,
        conversation_id: str,
        user_id: str,
        user_request: str,
        on_step: StepCallback | None = None,
    ) -> dict[str, Any]:
        """Process one user turn with multi-turn memory, multi-step reads, and approval-gated writes."""

        def emit(kind: str, text: str) -> None:
            if on_step:
                on_step(kind, text)

        history_rows = self.conversations.recent_messages(conversation_id, limit=10)
        history = [{"role": r.role, "content": r.content} for r in history_rows]
        self.conversations.add_message(conversation_id, "user", user_request)

        if is_out_of_scope_request(user_request):
            reply = (
                "I can't delete records, confirm orders, post invoices, reconcile payments, or send to vendors. "
                "I enforce a safe draft-only policy. I can search records or prepare drafts for your approval instead."
            )
            self.conversations.add_message(conversation_id, "assistant", reply)
            return {"status": "COMPLETED", "response": reply, "observations": []}

        observations: list[dict[str, Any]] = []
        for _step in range(MAX_READ_STEPS):
            emit("thinking", "Thinking...")
            decision = self._decide_next_step(
                user_request=user_request,
                history=history,
                observations=observations,
            )
            action = str(decision.get("action", "reply")).lower()
            tool_name = _normalize_tool_name(str(decision.get("tool") or ""))

            if action != "tool" or not tool_name:
                message = str(decision.get("message") or "").strip()
                if observations and not message:
                    message = self._summarize_observations(user_request=user_request, observations=observations)
                elif not message:
                    message = "How can I help with Odoo today?"
                self.conversations.add_message(conversation_id, "assistant", message)
                return {"status": "COMPLETED", "response": message, "observations": observations}

            contract = TOOL_REGISTRY.get(tool_name)
            if contract is None:
                emit("warn", f"Model suggested unknown tool '{tool_name}'; asking it to pick a registered tool.")
                observations.append({"error": f"Tool '{tool_name}' does not exist. Choose only from the listed tools."})
                continue

            arguments = _coerce_args(tool_name, decision.get("arguments"))

            # Write tool -> policy check + durable LangGraph approval interrupt!
            if contract.risk_level == "write":
                if detect_prompt_injection(user_request):
                    reply = "Blocked by policy: potential prompt-injection or approval-bypass instruction detected."
                    self.conversations.add_message(conversation_id, "assistant", reply)
                    return {"status": "BLOCKED", "response": reply, "observations": observations}
                policy = evaluate_policy(
                    tool_name=tool_name,
                    arguments=arguments,
                    allowed_tools=list(TOOL_REGISTRY),
                    user_request=user_request,
                    retrieved_records=observations,
                )
                if not policy.get("allowed"):
                    missing = policy.get("missing_arguments")
                    if missing:
                        reply = (
                            f"To run `{tool_name}`, I still need: {', '.join(missing)}. "
                            "Could you provide those details?"
                        )
                    else:
                        reply = f"Blocked by policy: {policy.get('reason')}"
                    self.conversations.add_message(conversation_id, "assistant", reply)
                    return {"status": "NEEDS_INFO" if missing else "BLOCKED", "response": reply, "observations": []}

                return self._start_write_execution(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    user_request=user_request,
                    tool_name=tool_name,
                    arguments=arguments,
                    observations=observations,
                )

            # Read tool -> execute immediately & loop so agent can chain follow-up reads or summarize
            started = time.perf_counter()
            emit("tool_start", f"Calling {tool_name}({json.dumps(arguments, ensure_ascii=False)})")
            try:
                result = self._call_read(tool_name, arguments)
                elapsed = time.perf_counter() - started
                count = _count_records(result)
                emit("tool_done", f"{tool_name} finished in {elapsed:.2f}s ({count})")
                observations.append({"tool": tool_name, "arguments": arguments, "result": result})
                self.conversations.add_message(
                    conversation_id,
                    "tool",
                    f"{tool_name}: {count}",
                    tool_name=tool_name,
                )
            except Exception as error:
                elapsed = time.perf_counter() - started
                emit("tool_error", f"{tool_name} failed in {elapsed:.2f}s: {error}")
                observations.append({"tool": tool_name, "error": str(error)})

        # Hit read step cap -> summarize everything collected so far
        emit("thinking", "Summarizing results...")
        summary = self._summarize_observations(user_request=user_request, observations=observations)
        self.conversations.add_message(conversation_id, "assistant", summary)
        return {"status": "COMPLETED", "response": summary, "observations": observations}

    def _compile_write_graph(self, execution_id: str, requesting_user_id: str):
        def create_approval(state: AgentState) -> dict[str, Any]:
            tool_name = state["selected_tool"]
            contract = TOOL_REGISTRY[tool_name]
            args = state.get("tool_arguments", {})
            with self.checkpointer._lock, self.session_factory() as session:
                invocation = ToolInvocation(
                    execution_id=execution_id,
                    tool_name=tool_name,
                    tool_version=contract.version,
                    arguments_hash="pending",
                )
                session.add(invocation)
                session.flush()
                approval = ApprovalEngine(session).create_request(
                    execution_id=execution_id,
                    tool_invocation=invocation,
                    requesting_user_id=requesting_user_id,
                    assigned_approver_id=None,
                    assigned_role="approver",
                    action_arguments=args,
                    preconditions=state.get("preconditions", {}),
                    risk_level="write",
                )
                invocation.arguments_hash = approval.canonical_action_hash
                key = operation_key(
                    execution_id,
                    approval.canonical_action_hash,
                    tool_name=tool_name,
                    tool_version=contract.version,
                )
                session.add(
                    Operation(
                        execution_id=execution_id,
                        tool_invocation_id=invocation.id,
                        operation_key=key,
                        state="PENDING",
                    )
                )
                session.commit()
                return {
                    "approval_id": approval.id,
                    "status": approval.status,
                    "operation_key": key,
                }

        def plan_fixed(state: AgentState) -> dict[str, Any]:
            tool_name = state["selected_tool"]
            contract = TOOL_REGISTRY[tool_name]
            return {
                "domain": contract.erp_domain,
                "allowed_tools": [tool_name],
                "action_type": "write",
                "selected_tool": tool_name,
                "tool_arguments": state.get("tool_arguments", {}),
            }

        return build_agent_graph(
            read_tool=self._call_read,
            write_tool=self._call_write,
            create_approval=create_approval,
            planner=plan_fixed,
            checkpointer=self.checkpointer,
        )

    def _start_write_execution(
        self,
        *,
        conversation_id: str,
        user_id: str,
        user_request: str,
        tool_name: str,
        arguments: dict[str, Any],
        observations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        with self.session_factory() as session:
            manager = ExecutionManager(session)
            execution = manager.create(
                requesting_user_id=user_id,
                workflow_name=tool_name,
                workflow_version=TOOL_REGISTRY[tool_name].version,
                input_payload={"user_request": user_request, "arguments": arguments},
                channel="cli",
            )
            manager.transition(execution.id, "QUEUED")
            manager.transition(execution.id, "RUNNING")
            execution_id = execution.id

        graph = self._compile_write_graph(execution_id, user_id)
        result = graph.invoke(
            {
                "execution_id": execution_id,
                "requesting_user_id": user_id,
                "channel": "cli",
                "user_request": user_request,
                "selected_tool": tool_name,
                "tool_arguments": arguments,
                "retrieved_records": observations,
            },
            config={"configurable": {"thread_id": execution_id}},
        )
        interrupt_val = result["__interrupt__"][0].value
        with self.session_factory() as session:
            ExecutionManager(session).transition(
                execution_id,
                "AWAITING_APPROVAL",
                {"approval_id": interrupt_val.get("approval_id"), "tool_name": tool_name},
            )
        return {
            "status": "AWAITING_APPROVAL",
            "execution_id": execution_id,
            "conversation_id": conversation_id,
            "approval": interrupt_val,
            "observations": observations,
        }

    def resume_write(
        self,
        *,
        conversation_id: str,
        execution_id: str,
        approval_id: str,
        decision: str,
        approver_user_id: str,
        user_request: str,
    ) -> dict[str, Any]:
        with self.session_factory() as session:
            manager = ExecutionManager(session)
            execution = manager.get(execution_id)
            if execution is None:
                raise LookupError("Execution not found.")
            engine = ApprovalEngine(session)
            approval = engine.decide(
                approval_id=approval_id,
                approver_user_id=approver_user_id,
                decision=decision,
            )
            tool_name = approval.action_name
            contract = TOOL_REGISTRY[tool_name]
            args = approval.action_arguments
            token = ""
            if decision == "APPROVED":
                engine.validate_execution(
                    approval_id,
                    args,
                    tool_name,
                    contract.version,
                    execution_id=execution_id,
                )
                token = issue_approval_token(
                    self.signing_key,
                    execution_id=execution_id,
                    requesting_user_id=execution.requesting_user_id,
                    mapped_odoo_identity=self.mapped_odoo_identity,
                    approval_id=approval_id,
                    arguments=args,
                    tool_name=tool_name,
                    tool_version=contract.version,
                )
                engine.consume(approval_id)
            manager.transition(execution_id, "QUEUED", {"approval_decision": decision})
            manager.transition(execution_id, "RUNNING")

        graph = self._compile_write_graph(execution_id, execution.requesting_user_id)
        result = graph.invoke(
            Command(resume={"status": decision, "approval_token": token}),
            config={"configurable": {"thread_id": execution_id}},
        )

        final_state = "FAILED" if result.get("error") else "COMPLETED"
        if decision != "APPROVED":
            friendly = f"Cancelled — `{tool_name}` was rejected and no changes were made in Odoo."
        elif result.get("error"):
            friendly = f"Write `{tool_name}` did not complete: {result['error']}"
        else:
            friendly = self._summarize_observations(
                user_request=user_request,
                observations=[{"tool": tool_name, "result": result.get("erp_result", {})}],
            )

        with self.session_factory() as session:
            manager = ExecutionManager(session)
            manager.set_result(execution_id, {"response": friendly, "error": result.get("error")})
            manager.transition(execution_id, final_state, {"approval_decision": decision})
        self.conversations.add_message(conversation_id, "assistant", friendly, execution_id=execution_id)
        return {
            "status": final_state,
            "response": friendly,
            "observations": (
                [{"tool": tool_name, "result": result["erp_result"]}]
                if decision == "APPROVED" and result.get("erp_result") and not result.get("error")
                else []
            ),
        }


def _compact_observations_for_llm(observations: list[dict[str, Any]], max_items: int = 12) -> list[dict[str, Any]]:
    """Keep prompts fast and safe for small local models while preserving counts and key fields."""
    compacted: list[dict[str, Any]] = []
    for obs in observations[-4:]:
        entry: dict[str, Any] = {"tool": obs.get("tool")}
        if "error" in obs:
            entry["error"] = str(obs["error"])[:300]
            compacted.append(entry)
            continue
        result = obs.get("result")
        if isinstance(result, dict):
            summary: dict[str, Any] = {}
            for key, value in result.items():
                if key == "tool":
                    continue
                if isinstance(value, list):
                    summary[key] = value[:max_items]
                    summary[f"{key}_total_count"] = len(value)
                    if len(value) > max_items:
                        summary[f"{key}_truncated"] = True
                else:
                    summary[key] = value
            entry["result"] = summary
        else:
            entry["result"] = result
        compacted.append(entry)
    return compacted


def _count_records(result: dict[str, Any]) -> str:
    for key, value in result.items():
        if key == "tool":
            continue
        if isinstance(value, list):
            return f"{len(value)} records"
    return "ok"


def _parse_mcp_content(res: Any) -> dict[str, Any]:
    content = getattr(res, "content", None) or []
    for item in content:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {"text": text}
    return {"result": str(content)}
