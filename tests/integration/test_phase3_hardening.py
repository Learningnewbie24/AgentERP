"""Regression tests for Phase 3 security and correctness hardening fixes."""

from __future__ import annotations

import os
import unittest
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from agent_erp.api.app import create_app
from agent_erp.approvals.engine import ApprovalEngine
from agent_erp.database.models import ApprovalRequest, Base, Job, ToolInvocation, User
from agent_erp.execution.manager import ExecutionManager
from agent_erp.execution.worker import Worker
from agent_erp.integrations.odoo.client import OdooTimeoutError, OdooUnknownOutcomeError
from agent_erp.workflows.fixed_purchase import FixedPurchaseWorkflow


class Phase3HardeningTests(unittest.TestCase):
    def setUp(self):
        os.environ["AGENTERP_API_KEY"] = "hardening-test-key"
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        with self.Session() as session:
            session.add_all(
                [
                    User(id="user-1", username="alice", role="requester", active=True),
                    User(id="user-2", username="bob", role="approver", active=True),
                ]
            )
            session.commit()
        self.client = TestClient(create_app(self.Session))

    def tearDown(self):
        self.client.close()

    def _headers(self, user_id: str) -> dict[str, str]:
        return {"X-AgentERP-API-Key": "hardening-test-key", "X-AgentERP-User-ID": user_id}

    def test_requester_cannot_self_approve_or_spoof_approver_via_api(self):
        exec_res = self.client.post(
            "/api/executions",
            headers=self._headers("user-1"),
            json={
                "workflow_name": "fixed_purchase_draft",
                "workflow_version": "1.0.0",
                "requesting_user_id": "user-1",
                "input_payload": {},
            },
        )
        exec_id = exec_res.json()["id"]
        appr_res = self.client.post(
            "/api/approvals",
            headers=self._headers("user-1"),
            json={
                "execution_id": exec_id,
                "tool_name": "create_draft_purchase_order",
                "tool_version": "1.0.0",
                "requesting_user_id": "user-1",
                "action_arguments": {"vendor_id": 1},
                "assigned_role": "approver",
            },
        )
        self.assertEqual(appr_res.status_code, 200)
        appr_id = appr_res.json()["approval_id"]

        # Self-approval attempt with spoofed body fields is still bound to actor_id=user-1 -> 403
        bad = self.client.post(
            f"/api/approvals/{appr_id}/approve",
            headers=self._headers("user-1"),
            json={"approver_user_id": "user-2", "allow_self_approval": True},
        )
        self.assertEqual(bad.status_code, 403)

        # Valid approver succeeds
        good = self.client.post(
            f"/api/approvals/{appr_id}/approve",
            headers=self._headers("user-2"),
            json={"reason": "looks good"},
        )
        self.assertEqual(good.status_code, 200)
        self.assertEqual(good.json()["status"], "APPROVED")

    def test_execution_ownership_is_enforced(self):
        exec_res = self.client.post(
            "/api/executions",
            headers=self._headers("user-1"),
            json={
                "workflow_name": "fixed_purchase_draft",
                "workflow_version": "1.0.0",
                "requesting_user_id": "user-1",
            },
        )
        exec_id = exec_res.json()["id"]
        self.assertEqual(
            self.client.get(f"/api/executions/{exec_id}", headers=self._headers("user-2")).status_code, 403
        )
        self.assertEqual(
            self.client.get(f"/api/executions/{exec_id}/events", headers=self._headers("user-2")).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(f"/api/executions/{exec_id}/cancel", headers=self._headers("user-2"), json={}).status_code,
            403,
        )
        self.assertEqual(self.client.get("/api/executions", headers=self._headers("user-2")).json(), [])

    def test_create_approval_returns_404_for_missing_execution(self):
        res = self.client.post(
            "/api/approvals",
            headers=self._headers("user-1"),
            json={
                "execution_id": "does-not-exist",
                "tool_name": "create_contact",
                "tool_version": "1.0.0",
                "requesting_user_id": "user-1",
                "action_arguments": {"name": "X"},
            },
        )
        self.assertEqual(res.status_code, 404)

    def test_approval_cannot_be_reused_across_executions(self):
        with Session(self.engine) as session:
            session.add_all(
                [
                    User(id="u1", username="u1", role="requester", active=True),
                    User(id="u2", username="u2", role="approver", active=True),
                ]
            )
            mgr = ExecutionManager(session)
            e1 = mgr.create(requesting_user_id="u1", workflow_name="w", workflow_version="1", input_payload={})
            e2 = mgr.create(requesting_user_id="u1", workflow_name="w", workflow_version="1", input_payload={})
            inv = ToolInvocation(
                execution_id=e1.id, tool_name="create_contact", tool_version="1.0.0", arguments_hash="x"
            )
            session.add(inv)
            session.flush()
            eng = ApprovalEngine(session)
            appr = eng.create_request(
                execution_id=e1.id,
                tool_invocation=inv,
                requesting_user_id="u1",
                assigned_approver_id="u2",
                assigned_role="approver",
                action_arguments={"name": "Acme"},
                preconditions={},
                risk_level="write",
            )
            eng.decide(approval_id=appr.id, approver_user_id="u2", decision="APPROVED")
            with self.assertRaisesRegex(PermissionError, "execution"):
                eng.validate_execution(appr.id, {"name": "Acme"}, "create_contact", "1.0.0", execution_id=e2.id)

            eng.consume(appr.id)
            with self.assertRaisesRegex(PermissionError, "not approved"):
                eng.validate_execution(appr.id, {"name": "Acme"}, "create_contact", "1.0.0", execution_id=e1.id)

    def test_odoo_timeout_and_unknown_outcome_mark_operation_unknown(self):
        for exc in (OdooTimeoutError("timed out"), OdooUnknownOutcomeError("ambiguous")):
            with Session(self.engine) as session:
                wf = FixedPurchaseWorkflow(
                    session,
                    inventory_read=lambda _p: {"available": True, "vendor_price": "12.50"},
                    mcp_write=lambda _p, e=exc: (_ for _ in ()).throw(e),
                    verifier=lambda oid: {"id": oid, "state": "draft"},
                    signing_key="test-signing-key-32-characters-long",
                )
                created = wf.run(
                    requesting_user_id="user-1",
                    vendor_id=10,
                    company_id=1,
                    currency_id=2,
                    product_id=20,
                    uom_id=3,
                    quantity="5",
                    unit_price="12.50",
                )
                appr = session.get(ApprovalRequest, created["approval_id"])
                appr.status = "APPROVED"
                session.commit()
                res = wf.execute_approved(execution_id=created["execution_id"], approval_id=created["approval_id"])
                self.assertEqual(res["status"], "UNKNOWN")

    def test_vendor_price_change_voids_approval(self):
        inventory = {"available": True, "vendor_price": "12.50"}
        with Session(self.engine) as session:
            wf = FixedPurchaseWorkflow(
                session,
                inventory_read=lambda _p: inventory,
                mcp_write=lambda _p: {"order": {"id": 77, "state": "draft"}},
                verifier=lambda oid: {"id": oid, "state": "draft"},
                signing_key="test-signing-key-32-characters-long",
            )
            created = wf.run(
                requesting_user_id="user-1",
                vendor_id=10,
                company_id=1,
                currency_id=2,
                product_id=20,
                uom_id=3,
                quantity="5",
                unit_price="12.50",
            )
            appr = session.get(ApprovalRequest, created["approval_id"])
            appr.status = "APPROVED"
            session.commit()
            inventory["vendor_price"] = "19.99"
            with self.assertRaisesRegex(PermissionError, "Vendor price"):
                wf.execute_approved(execution_id=created["execution_id"], approval_id=created["approval_id"])

    def test_recover_expired_leases_marks_exhausted_job_failed(self):
        with Session(self.engine) as session:
            ex = ExecutionManager(session).create(
                requesting_user_id="user-1",
                workflow_name="w",
                workflow_version="1",
                input_payload={},
            )
            job = Job(
                execution_id=ex.id,
                job_type="t",
                status="RUNNING",
                payload={},
                attempts=3,
                max_attempts=3,
                lease_expires_at=datetime.now(UTC) - timedelta(seconds=10),
                available_at=datetime.now(UTC),
            )
            session.add(job)
            session.commit()
            worker = Worker(session)
            self.assertEqual(worker.recover_expired_leases(), 1)
            session.refresh(job)
            self.assertEqual(job.status, "FAILED")


if __name__ == "__main__":
    unittest.main()
