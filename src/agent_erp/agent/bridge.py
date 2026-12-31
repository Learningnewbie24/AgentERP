"""Bridge between the durable Phase 3 execution engine and Phase 4 LangGraph agent."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.types import Command
from sqlalchemy.orm import Session, sessionmaker

from agent_erp.execution.manager import ExecutionManager
from agent_erp.integrations.odoo.client import OdooClient
from agent_erp.mcp.manager import MCPConnectionManager
from agent_erp.tools.executor import execute_tool
from agent_erp.tools.registry import TOOL_REGISTRY

from .approval_helpers import create_approval_record, decide_and_prepare_resume, finalize_write_execution
from .checkpoints import SQLAlchemyCheckpointSaver
from .graph import PlannerFn, PreconditionFn, build_agent_graph
from .preconditions import recheck_write_preconditions
from .state import AgentState


class AgentExecutionBridge:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        odoo_client: OdooClient | None = None,
        mcp_manager: MCPConnectionManager | None = None,
        signing_key: str,
        catalog: dict[str, Any] | None = None,
        planner: PlannerFn | None = None,
        precondition_checker: PreconditionFn | None = None,
        mapped_odoo_identity: str = "odoo-user",
    ) -> None:
        self.session_factory = session_factory
        self.odoo_client = odoo_client
        self.mcp_manager = mcp_manager
        self.signing_key = signing_key
        self.catalog = catalog
        self.planner = planner
        self.precondition_checker = precondition_checker
        self.mapped_odoo_identity = mapped_odoo_identity
        self.checkpointer = SQLAlchemyCheckpointSaver(session_factory)

    def _compile_graph(self, execution_id: str, requesting_user_id: str, *, approval_token: str = ""):
        def read_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            if self.mcp_manager is not None:
                return self.mcp_manager.call_tool(tool_name, arguments)
            if self.odoo_client is None:
                raise RuntimeError("Neither MCP manager nor Odoo client is configured.")
            return execute_tool(self.odoo_client, tool_name, arguments, catalog=self.catalog)

        def write_tool(tool_name: str, arguments: dict[str, Any], approval_token: str) -> dict[str, Any]:
            if self.mcp_manager is not None:
                return self.mcp_manager.call_tool(tool_name, arguments, approval_token=approval_token)
            if self.odoo_client is None:
                raise RuntimeError("Neither MCP manager nor Odoo client is configured.")
            return execute_tool(
                self.odoo_client,
                tool_name,
                arguments,
                catalog=self.catalog,
                signing_key=self.signing_key,
                approval_token=approval_token,
            )

        def create_approval(state: AgentState) -> dict[str, Any]:
            tool_name = state["selected_tool"]
            contract = TOOL_REGISTRY.get(tool_name)
            version = contract.version if contract is not None else "1.0.0"
            return create_approval_record(
                self.session_factory,
                self.checkpointer._lock,
                execution_id=execution_id,
                requesting_user_id=requesting_user_id,
                tool_name=tool_name,
                tool_version=version,
                arguments=state.get("tool_arguments", {}),
                preconditions=state.get("preconditions", {}),
            )

        def default_recheck(state: AgentState) -> dict[str, Any]:
            available = (
                {t.name for t in self.mcp_manager.get_available_tools() if t.is_read_only}
                if self.mcp_manager is not None
                else {name for name, c in TOOL_REGISTRY.items() if c.risk_level == "read"}
            )
            return recheck_write_preconditions(read_tool, state, available_read_tools=available)

        return build_agent_graph(
            read_tool=read_tool,
            write_tool=write_tool,
            create_approval=create_approval,
            recheck_preconditions=self.precondition_checker or default_recheck,
            planner=self.planner,
            checkpointer=self.checkpointer,
            approval_token=approval_token,
        )

    def start(
        self,
        *,
        requesting_user_id: str,
        user_request: str,
        channel: str = "cli",
        selected_tool: str = "",
        tool_arguments: dict[str, Any] | None = None,
        preconditions: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self.session_factory() as session:
            manager = ExecutionManager(session)
            execution = manager.create(
                requesting_user_id=requesting_user_id,
                workflow_name="agent_erp_workflow",
                workflow_version="1.0.0",
                input_payload={"user_request": user_request, "selected_tool": selected_tool},
                channel=channel,
            )
            manager.transition(execution.id, "QUEUED")
            manager.transition(execution.id, "RUNNING")
            execution_id = execution.id

        graph = self._compile_graph(execution_id, requesting_user_id)
        initial: AgentState = {
            "execution_id": execution_id,
            "requesting_user_id": requesting_user_id,
            "channel": channel,
            "user_request": user_request,
            "preconditions": preconditions or {},
        }
        if selected_tool:
            initial["selected_tool"] = selected_tool
        if tool_arguments is not None:
            initial["tool_arguments"] = tool_arguments

        result = graph.invoke(initial, config={"configurable": {"thread_id": execution_id}})
        if "__interrupt__" in result:
            interrupt_val = result["__interrupt__"][0].value
            with self.session_factory() as session:
                ExecutionManager(session).transition(
                    execution_id,
                    "AWAITING_APPROVAL",
                    {"approval_id": interrupt_val.get("approval_id"), "tool_name": interrupt_val.get("tool_name")},
                )
            return {
                "status": "AWAITING_APPROVAL",
                "execution_id": execution_id,
                "approval": interrupt_val,
            }

        final_state = "FAILED" if result.get("error") else "COMPLETED"
        with self.session_factory() as session:
            manager = ExecutionManager(session)
            manager.set_result(execution_id, {"response": result.get("response", ""), "error": result.get("error")})
            manager.transition(execution_id, final_state, {"tool": result.get("selected_tool", "")})
        return {"status": final_state, "execution_id": execution_id, "result": result}

    def resume_after_approval(
        self,
        *,
        execution_id: str,
        approval_id: str,
        decision: str,
        approver_user_id: str,
        allow_self_approval: bool = False,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        requesting_user_id, _tool_name, _tool_version, token = decide_and_prepare_resume(
            self.session_factory,
            signing_key=self.signing_key,
            execution_id=execution_id,
            approval_id=approval_id,
            decision=decision,
            approver_user_id=approver_user_id,
            tool_version_lookup=lambda name: TOOL_REGISTRY[name].version if name in TOOL_REGISTRY else "1.0.0",
            mapped_odoo_identity=self.mapped_odoo_identity,
            allow_self_approval=allow_self_approval,
        )

        if on_event:
            on_event("approval_decision", {"approval_id": approval_id, "decision": decision})

        graph = self._compile_graph(execution_id, requesting_user_id, approval_token=token)
        result = graph.invoke(
            Command(resume={"status": decision}),
            config={"configurable": {"thread_id": execution_id}},
        )
        outcome = str(result.get("outcome") or ("CANCELLED" if decision != "APPROVED" else "SUCCEEDED"))
        final_state = finalize_write_execution(
            self.session_factory,
            execution_id=execution_id,
            approval_decision=decision,
            outcome=outcome,
            friendly_message=str(result.get("response") or ""),
            erp_result=result.get("erp_result"),
            error=result.get("error"),
            error_type=result.get("error_type"),
        )
        return {"status": final_state, "outcome": outcome, "execution_id": execution_id, "result": result}
