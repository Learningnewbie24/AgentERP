from collections.abc import Callable
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from agent_erp.approvals.engine import ApprovalEngine
from agent_erp.database.models import Operation, ToolInvocation
from agent_erp.execution.manager import ExecutionManager
from agent_erp.integrations.odoo.client import OdooTimeoutError, OdooUnknownOutcomeError
from agent_erp.integrations.odoo.purchase import validate_draft_purchase_arguments
from agent_erp.security.approval_context import issue_approval_token, operation_key


class FixedPurchaseWorkflow:
    def __init__(
        self,
        session: Session,
        *,
        inventory_read: Callable[[dict[str, Any]], dict[str, Any]],
        mcp_write: Callable[[dict[str, Any]], dict[str, Any]],
        verifier: Callable[[int], dict[str, Any]],
        signing_key: str,
        mapped_odoo_identity: str = "odoo-user",
    ) -> None:
        self.session = session
        self.inventory_read = inventory_read
        self.mcp_write = mcp_write
        self.verifier = verifier
        self.signing_key = signing_key
        self.mapped_odoo_identity = mapped_odoo_identity

    def run(
        self,
        *,
        requesting_user_id: str,
        vendor_id: int,
        company_id: int,
        currency_id: int,
        product_id: int,
        uom_id: int,
        quantity: str,
        unit_price: str,
    ) -> dict[str, Any]:
        arguments = validate_draft_purchase_arguments(
            {
                "vendor_id": vendor_id,
                "company_id": company_id,
                "currency_id": currency_id,
                "lines": [
                    {
                        "product_id": product_id,
                        "uom_id": uom_id,
                        "quantity": quantity,
                        "unit_price": unit_price,
                    }
                ],
            }
        )
        manager = ExecutionManager(self.session)
        execution = manager.create(
            requesting_user_id=requesting_user_id,
            workflow_name="fixed_purchase_draft",
            workflow_version="1.0.0",
            input_payload=arguments,
        )
        manager.transition(execution.id, "QUEUED")
        manager.transition(execution.id, "RUNNING")

        inventory = self.inventory_read({"product_id": product_id})
        if not inventory.get("available"):
            manager.transition(execution.id, "FAILED", {"reason": "inventory unavailable"})
            return {"status": "FAILED", "execution_id": execution.id}

        invocation = ToolInvocation(
            execution_id=execution.id,
            tool_name="create_draft_purchase_order",
            tool_version="1.0.0",
            arguments_hash="pending",
        )
        self.session.add(invocation)
        self.session.flush()

        approval = ApprovalEngine(self.session).create_request(
            execution_id=execution.id,
            tool_invocation=invocation,
            requesting_user_id=requesting_user_id,
            assigned_approver_id=None,
            assigned_role="approver",
            action_arguments=arguments,
            preconditions={"inventory": inventory, "vendor_price": unit_price},
            risk_level="write",
        )
        invocation.arguments_hash = approval.canonical_action_hash
        key = operation_key(execution.id, approval.canonical_action_hash)
        operation = Operation(
            execution_id=execution.id,
            tool_invocation_id=invocation.id,
            operation_key=key,
            state="PENDING",
        )
        self.session.add(operation)
        self.session.commit()

        manager.transition(execution.id, "AWAITING_APPROVAL", {"approval_id": approval.id})
        return {
            "status": "AWAITING_APPROVAL",
            "execution_id": execution.id,
            "approval_id": approval.id,
            "operation_key": key,
            "arguments": arguments,
        }

    def execute_approved(self, *, execution_id: str, approval_id: str) -> dict[str, Any]:
        manager = ExecutionManager(self.session)
        execution = manager.get(execution_id)
        if execution is None:
            raise LookupError("Execution not found.")

        approval_engine = ApprovalEngine(self.session)
        approval = approval_engine.validate_execution(
            approval_id,
            execution.input_payload,
            "create_draft_purchase_order",
            "1.0.0",
            execution_id=execution_id,
        )
        current_inventory = self.inventory_read({"product_id": execution.input_payload["lines"][0]["product_id"]})
        if not current_inventory.get("available"):
            approval.status = "VOIDED"
            self.session.commit()
            raise PermissionError("Stock preconditions changed; approval is voided.")

        expected_price = approval.preconditions.get("vendor_price")
        observed_price = current_inventory.get("vendor_price")
        if expected_price is not None and observed_price is not None:
            if Decimal(str(observed_price)) != Decimal(str(expected_price)):
                approval.status = "VOIDED"
                self.session.commit()
                raise PermissionError("Vendor price precondition changed; approval is voided.")

        operation = self.session.query(Operation).filter(Operation.execution_id == execution_id).one()
        manager.transition(execution_id, "QUEUED")
        manager.transition(execution_id, "RUNNING")
        approval_engine.consume(approval_id)
        operation.state = "IN_FLIGHT"
        invocation = self.session.get(ToolInvocation, approval.tool_invocation_id)
        if invocation is not None:
            invocation.outcome = "IN_FLIGHT"
        self.session.commit()

        approval_token = issue_approval_token(
            self.signing_key,
            execution_id=execution_id,
            requesting_user_id=approval.requesting_user_id,
            mapped_odoo_identity=self.mapped_odoo_identity,
            approval_id=approval_id,
            arguments=execution.input_payload,
        )
        try:
            result = self.mcp_write(
                {
                    "approval_token": approval_token,
                    **execution.input_payload,
                }
            )
        except (TimeoutError, OdooTimeoutError, OdooUnknownOutcomeError):
            operation.state = "UNKNOWN"
            if invocation is not None:
                invocation.outcome = "UNKNOWN"
            manager.transition(execution_id, "FAILED", {"reason": "unknown Odoo write outcome"})
            self.session.commit()
            return {"status": "UNKNOWN", "execution_id": execution_id}
        except Exception as error:
            operation.state = "FAILED"
            operation.outcome_payload = {"error": type(error).__name__}
            if invocation is not None:
                invocation.outcome = "FAILED"
                invocation.result_payload = {"error": str(error)}
            manager.transition(execution_id, "FAILED", {"reason": str(error)})
            self.session.commit()
            return {"status": "FAILED", "execution_id": execution_id}

        order = result.get("order", {})
        order_id = order.get("id")
        if not isinstance(order_id, int):
            operation.state = "UNKNOWN"
            if invocation is not None:
                invocation.outcome = "UNKNOWN"
            manager.transition(execution_id, "FAILED", {"reason": "missing verified Odoo record"})
            self.session.commit()
            return {"status": "UNKNOWN", "execution_id": execution_id}

        verified = self.verifier(order_id)
        if verified.get("id") != order_id or verified.get("state") != "draft":
            operation.state = "UNKNOWN"
            if invocation is not None:
                invocation.outcome = "UNKNOWN"
            manager.transition(execution_id, "FAILED", {"reason": "Odoo verification failed"})
            self.session.commit()
            return {"status": "UNKNOWN", "execution_id": execution_id}

        operation.state = "SUCCEEDED"
        operation.erp_record_id = order_id
        operation.outcome_payload = verified
        if invocation is not None:
            invocation.outcome = "SUCCEEDED"
            invocation.result_payload = verified
        manager.transition(execution_id, "COMPLETED", {"erp_order_id": order_id})
        self.session.commit()
        return {"status": "COMPLETED", "execution_id": execution_id, "erp_order_id": order_id}
