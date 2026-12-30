import unittest
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from agent_erp.approvals.engine import ApprovalEngine
from agent_erp.database.models import ApprovalRequest, Base, Job, ToolInvocation, User
from agent_erp.execution.manager import ExecutionManager
from agent_erp.execution.worker import Worker
from agent_erp.workflows.fixed_purchase import FixedPurchaseWorkflow


class Phase3ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)

    def tearDown(self):
        self.session.close()

    def test_execution_transition_is_explicit(self):
        manager = ExecutionManager(self.session)
        execution = manager.create(
            requesting_user_id="user-1",
            workflow_name="test",
            workflow_version="1",
            input_payload={},
        )
        manager.transition(execution.id, "QUEUED")
        manager.transition(execution.id, "RUNNING")
        manager.transition(execution.id, "AWAITING_APPROVAL")
        execution = manager.transition(execution.id, "QUEUED")
        self.assertEqual(execution.state, "QUEUED")
        self.assertGreaterEqual(len(manager.events(execution.id)), 4)
        with self.assertRaises(ValueError):
            manager.transition(execution.id, "COMPLETED")

    def test_illegal_direct_transition_is_rejected(self):
        manager = ExecutionManager(self.session)
        execution = manager.create(
            requesting_user_id="user-1",
            workflow_name="test",
            workflow_version="1",
            input_payload={},
        )
        with self.assertRaises(ValueError):
            manager.transition(execution.id, "COMPLETED")

    def test_approval_rejects_requester_and_argument_tampering(self):
        requester = User(id="user-1", username="requester", role="requester", active=True)
        approver = User(id="user-2", username="approver", role="approver", active=True)
        self.session.add_all([requester, approver])
        manager = ExecutionManager(self.session)
        execution = manager.create(
            requesting_user_id="user-1",
            workflow_name="test",
            workflow_version="1",
            input_payload={"vendor_id": 10},
        )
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
            requesting_user_id="user-1",
            assigned_approver_id="user-2",
            assigned_role="approver",
            action_arguments={"vendor_id": 10},
            preconditions={},
            risk_level="write",
        )

        with self.assertRaisesRegex(PermissionError, "own"):
            ApprovalEngine(self.session).decide(
                approval_id=approval.id,
                approver_user_id="user-1",
                decision="APPROVED",
            )

        approved = ApprovalEngine(self.session).decide(
            approval_id=approval.id,
            approver_user_id="user-2",
            decision="APPROVED",
        )
        self.assertEqual(approved.status, "APPROVED")
        with self.assertRaisesRegex(PermissionError, "changed"):
            ApprovalEngine(self.session).validate_execution(
                approval.id,
                {"vendor_id": 99},
                "create_draft_purchase_order",
                "1.0.0",
            )

    def test_expired_approval_is_rejected(self):
        requester = User(id="user-1", username="requester", role="requester", active=True)
        approver = User(id="user-2", username="approver", role="approver", active=True)
        self.session.add_all([requester, approver])
        manager = ExecutionManager(self.session)
        execution = manager.create(
            requesting_user_id="user-1",
            workflow_name="test",
            workflow_version="1",
            input_payload={},
        )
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
            requesting_user_id="user-1",
            assigned_approver_id="user-2",
            assigned_role="approver",
            action_arguments={},
            preconditions={},
            risk_level="write",
            expires_in=timedelta(minutes=-1),
        )
        with self.assertRaisesRegex(PermissionError, "expired"):
            ApprovalEngine(self.session).decide(
                approval_id=approval.id,
                approver_user_id="user-2",
                decision="APPROVED",
            )

    def test_worker_claims_and_recovers_expired_leases(self):
        execution = ExecutionManager(self.session).create(
            requesting_user_id="user-1",
            workflow_name="test",
            workflow_version="1",
            input_payload={},
        )
        job = Job(
            execution_id=execution.id,
            job_type="fixed_purchase",
            status="QUEUED",
            payload={},
            attempts=0,
            max_attempts=5,
            available_at=datetime.now(UTC),
        )
        self.session.add(job)
        self.session.commit()

        worker = Worker(self.session, worker_id="worker-1", lease_seconds=1)
        claimed = worker.claim_next()
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.status, "RUNNING")
        claimed.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        self.session.commit()
        self.assertEqual(worker.recover_expired_leases(), 1)
        self.assertEqual(job.status, "QUEUED")

    def test_fixed_workflow_waits_for_approval(self):
        workflow = FixedPurchaseWorkflow(
            self.session,
            inventory_read=lambda payload: {"available": True},
            mcp_write=lambda payload: {"order": {"id": 77, "state": "draft"}},
            verifier=lambda order_id: {"id": order_id, "state": "draft"},
            signing_key="test-signing-key-32-characters-long",
        )
        result = workflow.run(
            requesting_user_id="user-1",
            vendor_id=10,
            company_id=1,
            currency_id=2,
            product_id=20,
            uom_id=3,
            quantity="5",
            unit_price="12.50",
        )
        self.assertEqual(result["status"], "AWAITING_APPROVAL")
        self.assertIn("operation_key", result)

    def test_fixed_workflow_changed_inventory_voids_approval(self):
        inventory = {"available": True}
        workflow = FixedPurchaseWorkflow(
            self.session,
            inventory_read=lambda payload: inventory,
            mcp_write=lambda payload: {"order": {"id": 77, "state": "draft"}},
            verifier=lambda order_id: {"id": order_id, "state": "draft"},
            signing_key="test-signing-key-32-characters-long",
        )
        result = workflow.run(
            requesting_user_id="user-1",
            vendor_id=10,
            company_id=1,
            currency_id=2,
            product_id=20,
            uom_id=3,
            quantity="5",
            unit_price="12.50",
        )
        approval = self.session.get(ApprovalRequest, result["approval_id"])
        self.assertIsNotNone(approval)
        approval.status = "APPROVED"
        self.session.commit()
        inventory["available"] = False
        with self.assertRaisesRegex(PermissionError, "voided"):
            workflow.execute_approved(
                execution_id=result["execution_id"],
                approval_id=result["approval_id"],
            )

    def test_fixed_workflow_completes_after_approval_and_verification(self):
        workflow = FixedPurchaseWorkflow(
            self.session,
            inventory_read=lambda payload: {"available": True},
            mcp_write=lambda payload: {"order": {"id": 77, "state": "draft"}},
            verifier=lambda order_id: {"id": order_id, "state": "draft"},
            signing_key="test-signing-key-32-characters-long",
        )
        result = workflow.run(
            requesting_user_id="user-1",
            vendor_id=10,
            company_id=1,
            currency_id=2,
            product_id=20,
            uom_id=3,
            quantity="5",
            unit_price="12.50",
        )
        approval = self.session.get(ApprovalRequest, result["approval_id"])
        approval.status = "APPROVED"
        self.session.commit()

        completed = workflow.execute_approved(
            execution_id=result["execution_id"],
            approval_id=result["approval_id"],
        )
        self.assertEqual(completed["status"], "COMPLETED")
        self.assertEqual(completed["erp_order_id"], 77)


if __name__ == "__main__":
    unittest.main()
