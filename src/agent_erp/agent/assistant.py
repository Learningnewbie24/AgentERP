"""LLM-first, multi-step conversational Odoo agent using dynamic MCP tool discovery."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from langchain_ollama import ChatOllama
from langgraph.types import Command
from sqlalchemy.orm import Session, sessionmaker

from agent_erp.approvals.engine import ApprovalEngine
from agent_erp.database.models import Operation, ToolInvocation
from agent_erp.execution.manager import ExecutionManager
from agent_erp.integrations.odoo.client import OdooClient, OdooTimeoutError, OdooUnknownOutcomeError
from agent_erp.mcp.adapter import filter_relevant_tools
from agent_erp.mcp.client import AgentERPMCPClient
from agent_erp.mcp.manager import DiscoveredTool, MCPConnection, MCPConnectionManager
from agent_erp.security.approval_context import issue_approval_token, operation_key
from agent_erp.tools.executor import execute_tool

from .checkpoints import SQLAlchemyCheckpointSaver
from .conversations import ConversationStore
from .graph import build_agent_graph
from .policy import evaluate_policy
from .prompting import SYSTEM_PROMPT, detect_prompt_injection, frame_untrusted_data
from .state import AgentState
from .tool_selection import is_out_of_scope_request

StepCallback = Callable[[str, str], None]
MAX_READ_STEPS = 5


def _local_discovered_tools() -> list[DiscoveredTool]:
    """Adapt local Odoo tool contracts to DiscoveredTool for direct (non-MCP) mode."""
    from agent_erp.tools.registry import TOOL_REGISTRY

    return [
        DiscoveredTool(
            name=c.name,
            description=f"[{c.erp_domain}] {c.description}",
            input_schema=c.input_schema,
            connection_name="local",
            is_read_only=(c.risk_level == "read"),
            title=f"{c.erp_domain}: {c.name}",
            version=c.version,
        )
        for c in TOOL_REGISTRY.values()
    ]


def _format_tool_menu(tools: list[DiscoveredTool]) -> str:
    """Format only the relevant discovered tools with bare names, enums, and nested item schemas."""
    lines: list[str] = []
    for tool in tools:
        schema = tool.llm_input_schema
        props = schema.get("properties", {})
        req = set(schema.get("required", []))
        arg_parts = []
        for pname, spec in props.items():
            star = "*" if pname in req else ""
            enum_vals = spec.get("enum")
            if isinstance(enum_vals, list) and enum_vals:
                ptype = "|".join(str(v) for v in enum_vals)
            elif spec.get("type") == "array" and isinstance(spec.get("items"), dict):
                item_props = spec["items"].get("properties", {})
                item_req = set(spec["items"].get("required", []))
                if item_props:
                    inner = ", ".join(f"{k}{'*' if k in item_req else ''}" for k in item_props)
                    ptype = f"list[{{{inner}}}]"
                else:
                    ptype = f"list[{spec['items'].get('type', 'any')}]"
            else:
                ptype = spec.get("type", "any")
            arg_parts.append(f"{pname}{star}:{ptype}")
        mode = "READ" if tool.is_read_only else "WRITE"
        desc = tool.description.strip().replace("\n", " ")[:120]
        lines.append(f"  {tool.name} ({mode}) args=({', '.join(arg_parts)}) — {desc}")
    return "\n".join(lines)


_GREETING_RE = re.compile(
    r"^\s*(hi|hello|hey|good\s+(morning|afternoon|evening)|thanks|thank\s+you|bye|who\s+are\s+you)\b[!?. ]*$",
    re.IGNORECASE,
)


def _format_write_confirmation(tool_name: str, erp_result: dict[str, Any]) -> str:
    """Deterministic confirmation message for verified writes (no extra LLM call or hallucination)."""
    status = str(erp_result.get("status", "completed"))
    record: dict[str, Any] | None = None
    for key, value in erp_result.items():
        if key not in {"tool", "status", "operation_key"} and isinstance(value, dict):
            record = value
            break
    if record is None:
        return f"Done — `{tool_name}` ({status})."
    details = []
    if record.get("id") is not None:
        details.append(f"ID {record['id']}")
    label = record.get("name") or record.get("partner_name")
    if label:
        details.append(f"{label}")
    if record.get("state"):
        details.append(f"state: {record['state']}")
    summary = ", ".join(details) if details else "verified in Odoo"
    return f"Done — `{tool_name}` {status} ({summary})."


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


def _coerce_args_from_schema(input_schema: dict[str, Any], raw_args: Any) -> dict[str, Any]:
    if not isinstance(raw_args, dict):
        return {}
    props = input_schema.get("properties", {})
    cleaned: dict[str, Any] = {}
    for key, value in raw_args.items():
        if key not in props or key == "approval_token" or value is None:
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


class ConversationalAgent:
    """Multi-turn, multi-step Odoo agent powered by dynamic MCP discovery and durable approvals."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        llm: ChatOllama,
        odoo_client: OdooClient | None = None,
        mcp_client: AgentERPMCPClient | None = None,
        mcp_manager: MCPConnectionManager | None = None,
        signing_key: str,
        mapped_odoo_identity: str = "odoo-user",
        max_tools_per_turn: int = 24,
    ) -> None:
        self.session_factory = session_factory
        self.llm = llm
        self.odoo_client = odoo_client
        self.signing_key = signing_key
        self.mapped_odoo_identity = mapped_odoo_identity
        self.max_tools_per_turn = max_tools_per_turn
        self.conversations = ConversationStore(session_factory)
        self.checkpointer = SQLAlchemyCheckpointSaver(session_factory)

        if mcp_manager is not None:
            self.mcp_manager: MCPConnectionManager | None = mcp_manager
        elif mcp_client is not None:
            self.mcp_manager = MCPConnectionManager([MCPConnection(name="default", target=mcp_client.target)])
        else:
            self.mcp_manager = None

    def available_tools(self) -> list[DiscoveredTool]:
        if self.mcp_manager is not None:
            return self.mcp_manager.get_available_tools()
        return _local_discovered_tools()

    def _tool_map(self) -> dict[str, DiscoveredTool]:
        return {tool.name: tool for tool in self.available_tools()}

    def _call_read(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.mcp_manager is not None:
            return self.mcp_manager.call_tool(tool_name, arguments)
        if self.odoo_client is None:
            raise RuntimeError("Neither MCP manager nor Odoo client is configured.")
        return execute_tool(self.odoo_client, tool_name, arguments)

    def _call_write(self, tool_name: str, arguments: dict[str, Any], approval_token: str) -> dict[str, Any]:
        if self.mcp_manager is not None:
            return self.mcp_manager.call_tool(tool_name, arguments, approval_token=approval_token)
        if self.odoo_client is None:
            raise RuntimeError("Neither MCP manager nor Odoo client is configured.")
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
        relevant_tools: list[DiscoveredTool],
    ) -> dict[str, Any]:
        history_text = "\n".join(f"{m['role'].upper()}: {m['content'][:500]}" for m in history[-8:]) or "(none)"
        compact_obs = _compact_observations_for_llm(observations)
        obs_text = frame_untrusted_data("tool_observations", compact_obs) if compact_obs else "(no tools called yet)"
        tool_menu = _format_tool_menu(relevant_tools)
        now_local = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z (%z)")
        prompt = (
            f"{SYSTEM_PROMPT}\n\n"
            f"Current local date & time: {now_local}\n"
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
            "For creating or updating records (mode WRITE), pick action='tool' as soon as all REQUIRED arguments "
            "(marked with *) are known — do NOT ask for optional arguments that the user did not mention.\n"
            "If a required arg (*) is missing, ask concisely with action='reply'.\n"
            "ALWAYS trust the CURRENT 'Relevant discovered tools' list below — ignore any older assistant message "
            "claiming a tool was unavailable.\n"
            "NEVER invent IDs. If you don't know a partner/product/employee ID, call a search read tool first.\n\n"
            f"Relevant discovered tools (READ=immediate, WRITE=requires human approval, *=required arg):\n"
            f"{tool_menu}\n\n"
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
        """Process one user turn with dynamic tool discovery, multi-step reads, and approval-gated writes."""

        def emit(kind: str, text: str) -> None:
            if on_step:
                on_step(kind, text)

        history_rows = self.conversations.recent_messages(conversation_id, limit=12)
        history = [{"role": r.role, "content": r.content} for r in history_rows]
        user_history = " ".join(r.content for r in history_rows if r.role == "user")
        history_text = f"{user_history} " + " ".join(r.content for r in history_rows[-4:] if r.role != "tool")
        self.conversations.add_message(conversation_id, "user", user_request)

        if is_out_of_scope_request(user_request):
            reply = (
                "I can't delete records, confirm orders, post invoices, reconcile payments, or send to vendors. "
                "I enforce a safe draft-only policy. I can search records or prepare drafts for your approval instead."
            )
            self.conversations.add_message(conversation_id, "assistant", reply)
            return {"status": "COMPLETED", "response": reply, "observations": []}

        if _GREETING_RE.match(user_request or ""):
            lower = user_request.strip().lower()
            if lower.startswith(("thanks", "thank")):
                reply = "You're welcome! Let me know what else you'd like to check or prepare in Odoo."
            elif "who are you" in lower:
                reply = (
                    "I'm AgentERP, your local Odoo 20 assistant. I can read records across your Odoo apps "
                    "and prepare safe draft writes for your approval."
                )
            else:
                reply = (
                    "Hello! How can I help with Odoo today? Ask me about inventory, purchasing, sales, "
                    "invoicing, manufacturing, projects, expenses, recruitment, HR, calendar, or contacts."
                )
            self.conversations.add_message(conversation_id, "assistant", reply)
            return {"status": "COMPLETED", "response": reply, "observations": []}

        discovered = self.available_tools()
        tool_map = {t.name: t for t in discovered}
        relevant_tools = filter_relevant_tools(
            discovered,
            user_request,
            history_text=history_text,
            max_tools=self.max_tools_per_turn,
        )

        observations: list[dict[str, Any]] = []
        seen_calls: set[tuple[str, str]] = set()
        for _step in range(MAX_READ_STEPS):
            emit("thinking", f"Thinking ({len(relevant_tools)}/{len(discovered)} relevant tools)...")
            decision = self._decide_next_step(
                user_request=user_request,
                history=history,
                observations=observations,
                relevant_tools=relevant_tools,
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

            discovered_tool = tool_map.get(tool_name)
            if discovered_tool is None:
                emit("warn", f"Model suggested unknown tool '{tool_name}'; asking it to pick a discovered tool.")
                observations.append({"error": f"Tool '{tool_name}' is not available. Choose only from listed tools."})
                continue

            arguments = _coerce_args_from_schema(discovered_tool.llm_input_schema, decision.get("arguments"))

            # Write (or unannotated fail-safe) tool -> policy check + durable LangGraph approval interrupt!
            if not discovered_tool.is_read_only:
                if detect_prompt_injection(user_request):
                    reply = "Blocked by policy: potential prompt-injection or approval-bypass instruction detected."
                    self.conversations.add_message(conversation_id, "assistant", reply)
                    return {"status": "BLOCKED", "response": reply, "observations": observations}
                required_fields = list(discovered_tool.llm_input_schema.get("required", []))
                policy = evaluate_policy(
                    tool_name=tool_name,
                    arguments=arguments,
                    allowed_tools=list(tool_map),
                    user_request=user_request,
                    retrieved_records=observations,
                    requires_approval_override=True,
                    required_arguments_override=required_fields,
                    tool_version_override=discovered_tool.version,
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
                    tool=discovered_tool,
                    arguments=arguments,
                    observations=observations,
                )

            # Read tool -> block repeated identical calls, then execute & loop
            call_sig = (tool_name, json.dumps(arguments, sort_keys=True, ensure_ascii=False))
            if call_sig in seen_calls:
                emit("warn", f"Skipped repeated call {tool_name}({call_sig[1]}).")
                break
            seen_calls.add(call_sig)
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

        emit("thinking", "Summarizing results...")
        summary = self._summarize_observations(user_request=user_request, observations=observations)
        self.conversations.add_message(conversation_id, "assistant", summary)
        return {"status": "COMPLETED", "response": summary, "observations": observations}

    def _compile_write_graph(self, execution_id: str, requesting_user_id: str, tool: DiscoveredTool):
        def create_approval(state: AgentState) -> dict[str, Any]:
            args = state.get("tool_arguments", {})
            with self.checkpointer._lock, self.session_factory() as session:
                invocation = ToolInvocation(
                    execution_id=execution_id,
                    tool_name=tool.name,
                    tool_version=tool.version,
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
                    tool_name=tool.name,
                    tool_version=tool.version,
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
            return {
                "domain": tool.connection_name,
                "allowed_tools": [tool.name],
                "action_type": "write",
                "selected_tool": tool.name,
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
        tool: DiscoveredTool,
        arguments: dict[str, Any],
        observations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        with self.session_factory() as session:
            manager = ExecutionManager(session)
            execution = manager.create(
                requesting_user_id=user_id,
                workflow_name=tool.name,
                workflow_version=tool.version,
                input_payload={"user_request": user_request, "arguments": arguments},
                channel="cli",
            )
            manager.transition(execution.id, "QUEUED")
            manager.transition(execution.id, "RUNNING")
            execution_id = execution.id

        graph = self._compile_write_graph(execution_id, user_id, tool)
        result = graph.invoke(
            {
                "execution_id": execution_id,
                "requesting_user_id": user_id,
                "channel": "cli",
                "user_request": user_request,
                "selected_tool": tool.name,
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
                {"approval_id": interrupt_val.get("approval_id"), "tool_name": tool.name},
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
            tool = self._tool_map().get(tool_name)
            if tool is None:
                raise LookupError(f"Discovered tool {tool_name!r} is no longer available.")
            args = approval.action_arguments
            token = ""
            if decision == "APPROVED":
                engine.validate_execution(
                    approval_id,
                    args,
                    tool.name,
                    tool.version,
                    execution_id=execution_id,
                )
                token = issue_approval_token(
                    self.signing_key,
                    execution_id=execution_id,
                    requesting_user_id=execution.requesting_user_id,
                    mapped_odoo_identity=self.mapped_odoo_identity,
                    approval_id=approval_id,
                    arguments=args,
                    tool_name=tool.name,
                    tool_version=tool.version,
                )
                engine.consume(approval_id)
                op_row = session.query(Operation).filter(Operation.execution_id == execution_id).first()
                if op_row is not None:
                    op_row.state = "IN_FLIGHT"
                inv_row = session.get(ToolInvocation, approval.tool_invocation_id)
                if inv_row is not None:
                    inv_row.outcome = "IN_FLIGHT"
                session.commit()
            manager.transition(execution_id, "QUEUED", {"approval_decision": decision})
            manager.transition(execution_id, "RUNNING")

        graph = self._compile_write_graph(execution_id, execution.requesting_user_id, tool)
        try:
            result = graph.invoke(
                Command(resume={"status": decision, "approval_token": token}),
                config={"configurable": {"thread_id": execution_id}},
            )
        except (TimeoutError, OdooTimeoutError, OdooUnknownOutcomeError) as error:
            with self.session_factory() as session:
                op_row = session.query(Operation).filter(Operation.execution_id == execution_id).first()
                if op_row is not None:
                    op_row.state = "UNKNOWN"
                inv_row = session.query(ToolInvocation).filter(ToolInvocation.execution_id == execution_id).first()
                if inv_row is not None:
                    inv_row.outcome = "UNKNOWN"
                manager = ExecutionManager(session)
                manager.set_result(execution_id, {"error": str(error), "status": "UNKNOWN"})
                manager.transition(execution_id, "FAILED", {"reason": "unknown Odoo write outcome"})
            unknown_msg = f"Outcome of `{tool.name}` is UNKNOWN ({error}). Do not retry blindly — check Odoo first."
            self.conversations.add_message(conversation_id, "assistant", unknown_msg, execution_id=execution_id)
            return {"status": "UNKNOWN", "response": unknown_msg, "observations": []}

        err_text = str(result.get("error") or "")
        is_unknown = bool(err_text) and any(
            marker in err_text.lower() for marker in ("timeout", "timed out", "unknown", "verification mismatch")
        )
        final_state = "FAILED" if err_text else "COMPLETED"
        if decision != "APPROVED":
            friendly = f"Cancelled — `{tool.name}` was rejected and no changes were made in Odoo."
        elif err_text:
            if is_unknown:
                friendly = (
                    f"Outcome of `{tool.name}` is UNKNOWN ({err_text}). "
                    "Please check Odoo before retrying to avoid duplicates."
                )
            else:
                friendly = f"Write `{tool.name}` did not complete: {err_text}"
        else:
            friendly = _format_write_confirmation(tool.name, result.get("erp_result", {}))

        with self.session_factory() as session:
            op_row = session.query(Operation).filter(Operation.execution_id == execution_id).first()
            inv_row = session.query(ToolInvocation).filter(ToolInvocation.execution_id == execution_id).first()
            erp_res = result.get("erp_result") or {}
            if decision != "APPROVED":
                if op_row is not None:
                    op_row.state = "CANCELLED"
                if inv_row is not None:
                    inv_row.outcome = "CANCELLED"
            elif err_text:
                outcome_label = "UNKNOWN" if is_unknown else "FAILED"
                if op_row is not None:
                    op_row.state = outcome_label
                    op_row.outcome_payload = {"error": err_text}
                if inv_row is not None:
                    inv_row.outcome = outcome_label
                    inv_row.result_payload = {"error": err_text}
            else:
                if op_row is not None:
                    op_row.state = "SUCCEEDED"
                    op_row.outcome_payload = erp_res
                    for _k, v in erp_res.items():
                        if isinstance(v, dict) and isinstance(v.get("id"), int):
                            op_row.erp_record_id = v["id"]
                            break
                if inv_row is not None:
                    inv_row.outcome = "SUCCEEDED"
                    inv_row.result_payload = erp_res
            manager = ExecutionManager(session)
            manager.set_result(execution_id, {"response": friendly, "error": result.get("error")})
            manager.transition(execution_id, final_state, {"approval_decision": decision})
        self.conversations.add_message(conversation_id, "assistant", friendly, execution_id=execution_id)
        return {
            "status": "UNKNOWN" if is_unknown else final_state,
            "response": friendly,
            "observations": (
                [{"tool": tool.name, "result": result["erp_result"]}]
                if decision == "APPROVED" and result.get("erp_result") and not err_text
                else []
            ),
        }
