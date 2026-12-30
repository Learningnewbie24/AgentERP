import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from agent_erp.database.models import ApprovalDecision, ApprovalRequest, AuditLog, ToolInvocation, User


def canonical_action_hash(tool_name: str, tool_version: str, arguments: dict) -> str:
    payload = {
        "tool": tool_name,
        "tool_version": tool_version,
        "arguments": arguments,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class ApprovalEngine:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create_request(
        self,
        *,
        execution_id: str,
        tool_invocation: ToolInvocation,
        requesting_user_id: str,
        assigned_approver_id: str | None,
        assigned_role: str | None,
        action_arguments: dict,
        preconditions: dict,
        risk_level: str,
        expires_in: timedelta = timedelta(minutes=15),
    ) -> ApprovalRequest:
        action_hash = canonical_action_hash(
            tool_invocation.tool_name,
            tool_invocation.tool_version,
            action_arguments,
        )
        request = ApprovalRequest(
            execution_id=execution_id,
            tool_invocation_id=tool_invocation.id,
            requesting_user_id=requesting_user_id,
            assigned_approver_id=assigned_approver_id,
            assigned_role=assigned_role,
            action_name=tool_invocation.tool_name,
            action_arguments=action_arguments,
            canonical_action_hash=action_hash,
            preconditions=preconditions,
            risk_level=risk_level,
            expires_at=datetime.now(UTC) + expires_in,
        )
        self.session.add(request)
        self.session.commit()
        self.session.refresh(request)
        return request

    def decide(
        self,
        *,
        approval_id: str,
        approver_user_id: str,
        decision: str,
        reason: str | None = None,
        allow_self_approval: bool = False,
        now: datetime | None = None,
    ) -> ApprovalRequest:
        approval = self.session.get(ApprovalRequest, approval_id)
        if approval is None:
            raise LookupError("Approval request not found.")
        if approval.status != "PENDING":
            raise PermissionError("Only pending approval requests can receive a decision.")

        approver = self.session.get(User, approver_user_id)
        if approver is None or not approver.active:
            raise PermissionError("The approver is not an active AgentERP user.")
        if approval.requesting_user_id == approver_user_id and not allow_self_approval:
            raise PermissionError("The requester cannot approve their own operation.")
        if approval.assigned_approver_id and approval.assigned_approver_id != approver_user_id:
            raise PermissionError("This approval is assigned to a different approver.")
        if approval.assigned_role and approver.role != approval.assigned_role:
            raise PermissionError("The approver does not hold the assigned role.")

        now = now or datetime.now(UTC)
        expiry = approval.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        if now >= expiry:
            approval.status = "EXPIRED"
            self.session.commit()
            raise PermissionError("The approval request has expired.")
        if decision not in {"APPROVED", "REJECTED"}:
            raise ValueError("Decision must be APPROVED or REJECTED.")

        approval.status = decision
        decision_row = ApprovalDecision(
            approval_id=approval.id,
            approver_user_id=approver_user_id,
            decision=decision,
            reason=reason,
        )
        self.session.add(decision_row)
        self.session.add(
            AuditLog(
                execution_id=approval.execution_id,
                actor_user_id=approver_user_id,
                action=f"APPROVAL_{decision}",
                payload={"approval_id": approval.id},
            )
        )
        self.session.commit()
        self.session.refresh(approval)
        return approval

    def validate_execution(
        self,
        approval_id: str,
        arguments: dict,
        tool_name: str,
        tool_version: str,
        *,
        execution_id: str | None = None,
        now: datetime | None = None,
    ) -> ApprovalRequest:
        approval = self.session.get(ApprovalRequest, approval_id)
        if approval is None:
            raise LookupError("Approval request not found.")
        if execution_id is not None and approval.execution_id != execution_id:
            raise PermissionError("Approval does not belong to this execution.")
        if approval.status != "APPROVED":
            raise PermissionError("The approval is not approved.")
        now = now or datetime.now(UTC)
        expiry = approval.expires_at
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        if now >= expiry:
            approval.status = "EXPIRED"
            self.session.commit()
            raise PermissionError("The approval has expired.")
        actual = canonical_action_hash(tool_name, tool_version, arguments)
        if not hmac.compare_digest(approval.canonical_action_hash, actual):
            approval.status = "VOIDED"
            self.session.commit()
            raise PermissionError("The approved action arguments have changed.")
        return approval

    def consume(self, approval_id: str) -> ApprovalRequest:
        approval = self.session.get(ApprovalRequest, approval_id)
        if approval is None:
            raise LookupError("Approval request not found.")
        if approval.status != "APPROVED":
            raise PermissionError("Only an APPROVED request can be consumed.")
        approval.status = "CONSUMED"
        self.session.add(
            AuditLog(
                execution_id=approval.execution_id,
                actor_user_id=approval.requesting_user_id,
                action="APPROVAL_CONSUMED",
                payload={"approval_id": approval.id},
            )
        )
        self.session.commit()
        self.session.refresh(approval)
        return approval
