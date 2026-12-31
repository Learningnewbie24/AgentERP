"""Shared durable approval, operation, and execution lifecycle helpers for agent runners."""

from __future__ import annotations

import threading
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agent_erp.approvals.engine import ApprovalEngine
from agent_erp.database.models import Operation, ToolInvocation
from agent_erp.execution.manager import ExecutionManager
from agent_erp.security.approval_context import issue_approval_token, operation_key


def create_approval_record(
    session_factory: sessionmaker[Session],
    lock: threading.RLock,
    *,
    execution_id: str,
    requesting_user_id: str,
    tool_name: str,
    tool_version: str,
    arguments: dict[str, Any],
    preconditions: dict[str, Any],
) -> dict[str, Any]:
    """Create ToolInvocation, ApprovalRequest, and Operation rows atomically."""
    with lock, session_factory() as session:
        invocation = ToolInvocation(
            execution_id=execution_id,
            tool_name=tool_name,
            tool_version=tool_version,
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
            action_arguments=arguments,
            preconditions=preconditions,
            risk_level="write",
        )
        invocation.arguments_hash = approval.canonical_action_hash
        key = operation_key(
            execution_id,
            approval.canonical_action_hash,
            tool_name=tool_name,
            tool_version=tool_version,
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


def decide_and_prepare_resume(
    session_factory: sessionmaker[Session],
    *,
    signing_key: str,
    execution_id: str,
    approval_id: str,
    decision: str,
    approver_user_id: str,
    tool_version_lookup: Any,
    mapped_odoo_identity: str = "odoo-user",
    allow_self_approval: bool = False,
) -> tuple[str, str, str, str]:
    """Record approval decision, issue HS256 token if approved, mark IN_FLIGHT, and requeue execution.

    Returns `(requesting_user_id, tool_name, tool_version, approval_token)`.
    """
    with session_factory() as session:
        manager = ExecutionManager(session)
        execution = manager.get(execution_id)
        if execution is None:
            raise LookupError("Execution not found.")
        engine = ApprovalEngine(session)
        approval = engine.decide(
            approval_id=approval_id,
            approver_user_id=approver_user_id,
            decision=decision,
            allow_self_approval=allow_self_approval,
        )
        tool_name = approval.action_name
        tool_version = str(tool_version_lookup(tool_name))
        args = approval.action_arguments
        token = ""
        if decision == "APPROVED":
            engine.validate_execution(
                approval_id,
                args,
                tool_name,
                tool_version,
                execution_id=execution_id,
            )
            token = issue_approval_token(
                signing_key,
                execution_id=execution_id,
                requesting_user_id=execution.requesting_user_id,
                mapped_odoo_identity=mapped_odoo_identity,
                approval_id=approval_id,
                arguments=args,
                tool_name=tool_name,
                tool_version=tool_version,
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
        return execution.requesting_user_id, tool_name, tool_version, token


def finalize_write_execution(
    session_factory: sessionmaker[Session],
    *,
    execution_id: str,
    approval_decision: str,
    outcome: str,
    friendly_message: str,
    erp_result: dict[str, Any] | None = None,
    error: str | None = None,
    error_type: str | None = None,
) -> str:
    """Persist final Operation, ToolInvocation, and Execution statuses. Returns execution final_state."""
    final_state = "COMPLETED" if outcome in {"SUCCEEDED", "CANCELLED"} else "FAILED"
    with session_factory() as session:
        op_row = session.query(Operation).filter(Operation.execution_id == execution_id).first()
        inv_row = session.query(ToolInvocation).filter(ToolInvocation.execution_id == execution_id).first()
        payload = erp_result or {}
        if outcome == "CANCELLED":
            if op_row is not None:
                op_row.state = "CANCELLED"
            if inv_row is not None:
                inv_row.outcome = "CANCELLED"
        elif outcome == "SUCCEEDED":
            if op_row is not None:
                op_row.state = "SUCCEEDED"
                op_row.outcome_payload = payload
                for value in payload.values():
                    if isinstance(value, dict) and isinstance(value.get("id"), int):
                        op_row.erp_record_id = value["id"]
                        break
            if inv_row is not None:
                inv_row.outcome = "SUCCEEDED"
                inv_row.result_payload = payload
        else:
            err_payload = {"error": error or friendly_message, "error_type": error_type or outcome}
            if op_row is not None:
                op_row.state = outcome
                op_row.outcome_payload = err_payload
            if inv_row is not None:
                inv_row.outcome = outcome
                inv_row.result_payload = err_payload

        manager = ExecutionManager(session)
        manager.set_result(
            execution_id,
            {"response": friendly_message, "error": error, "error_type": error_type, "outcome": outcome},
        )
        manager.transition(execution_id, final_state, {"approval_decision": approval_decision, "outcome": outcome})
    return final_state
