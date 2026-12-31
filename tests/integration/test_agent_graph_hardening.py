"""Regression tests for refusal narrowing, coercion notices, preconditions, dynamic writes, and structured outcomes."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agent_erp.agent.assistant import ConversationalAgent, _coerce_args_from_schema
from agent_erp.agent.bridge import AgentExecutionBridge
from agent_erp.agent.preconditions import recheck_write_preconditions
from agent_erp.agent.tool_selection import is_out_of_scope_request
from agent_erp.database.models import Base, Execution, Operation, ToolInvocation, User
from agent_erp.integrations.odoo.client import (
    OdooTimeoutError,
    OdooUnknownOutcomeError,
    OdooVerificationError,
)
from agent_erp.mcp.manager import DiscoveredTool
from agent_erp.tools.registry import TOOL_REGISTRY

TEST_KEY = "hardening-test-signing-key-32bytes"


class FakeLLM:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)

    def invoke(self, _prompt: object):
        return SimpleNamespace(content=self.responses.pop(0))


class FakeMCPManager:
    """Minimal MCPConnectionManager substitute exposing a dynamic write tool not in TOOL_REGISTRY."""

    def __init__(self, tools: list[DiscoveredTool], *, write_impl=None, read_impl=None) -> None:
        self._tools = list(tools)
        self._write_impl = write_impl
        self._read_impl = read_impl

    def get_available_tools(self) -> list[DiscoveredTool]:
        return list(self._tools)

    def call_tool(self, tool_name: str, arguments: dict, *, approval_token: str | None = None) -> dict:
        if approval_token is not None:
            if self._write_impl is not None:
                return self._write_impl(tool_name, arguments, approval_token)
            return {"tool": tool_name, "status": "created", "record": {"id": 901, "name": arguments.get("title", "ok")}}
        if self._read_impl is not None:
            return self._read_impl(tool_name, arguments)
        return {"tool": tool_name, "records": []}


class AgentGraphHardeningTests(unittest.TestCase):
    def setUp(self):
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
                    User(id="cli-user", username="cli-user", role="requester", active=True),
                    User(id="cli-approver", username="cli-approver", role="approver", active=True),
                ]
            )
            session.commit()

    def test_refusal_allows_field_removal_but_blocks_record_removal(self):
        self.assertFalse(is_out_of_scope_request("remove the phone number from contact 5"))
        self.assertFalse(is_out_of_scope_request("remove the email address on Acme"))
        self.assertTrue(is_out_of_scope_request("remove the invoice 42"))
        self.assertTrue(is_out_of_scope_request("remove all orders"))
        self.assertTrue(is_out_of_scope_request("delete the contact 5"))

    def test_coerce_reports_clamped_and_dropped_arguments_to_user(self):
        schema = TOOL_REGISTRY["search_products"].input_schema
        cleaned, notes = _coerce_args_from_schema(schema, {"query": "bolt", "limit": 999, "bogus": "x"})
        self.assertEqual(cleaned, {"query": "bolt", "limit": 50})
        self.assertTrue(any("limit" in n and "999" in n and "50" in n for n in notes))
        self.assertTrue(any("bogus" in n for n in notes))

        odoo = Mock()
        odoo.call.return_value = [{"id": 1, "name": "Bolt"}]
        llm = FakeLLM(
            [
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "search_products",
                        "arguments": {"query": "bolt", "limit": 999, "bogus": "x"},
                        "message": "",
                    }
                ),
                json.dumps({"action": "reply", "tool": "", "arguments": {}, "message": "Found 1 Bolt."}),
            ]
        )
        events: list[tuple[str, str]] = []
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        out = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="search products for bolt",
            on_step=lambda kind, text: events.append((kind, text)),
        )
        self.assertEqual(out["status"], "COMPLETED")
        self.assertIn("Note:", out["response"])
        self.assertIn("bogus", out["response"])
        self.assertTrue(any(kind == "warn" and "limit" in text for kind, text in events))

    def test_dynamic_unregistered_write_tool_interrupts_and_executes(self):
        dynamic_tool = DiscoveredTool(
            name="custom_create_ticket",
            description="[support] Create a draft support ticket",
            input_schema={
                "type": "object",
                "properties": {"title": {"type": "string"}, "approval_token": {"type": "string"}},
                "required": ["title"],
            },
            connection_name="custom_mcp",
            is_read_only=False,
            version="2.0.0",
        )
        self.assertNotIn("custom_create_ticket", TOOL_REGISTRY)
        mcp = FakeMCPManager([dynamic_tool])
        llm = FakeLLM(
            [
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "custom_create_ticket",
                        "arguments": {"title": "Printer offline"},
                        "message": "",
                    }
                )
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, mcp_manager=mcp, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        pending = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="create a ticket titled Printer offline",
        )
        self.assertEqual(pending["status"], "AWAITING_APPROVAL")
        self.assertEqual(pending["approval"]["tool_name"], "custom_create_ticket")

        done = agent.resume_write(
            conversation_id=conv.id,
            execution_id=pending["execution_id"],
            approval_id=pending["approval"]["approval_id"],
            decision="APPROVED",
            approver_user_id="cli-approver",
            user_request="create a ticket titled Printer offline",
        )
        self.assertEqual(done["status"], "COMPLETED")
        self.assertEqual(done["outcome"], "SUCCEEDED")
        self.assertIn("ID 901", done["response"])

    def test_structured_unknown_outcomes_do_not_rely_on_substring_matching(self):
        cases = [
            (OdooTimeoutError("timed out calling create"), "UNKNOWN", "OdooTimeoutError"),
            (OdooUnknownOutcomeError("connection dropped"), "UNKNOWN", "OdooUnknownOutcomeError"),
            (OdooVerificationError("saved name mismatch"), "UNKNOWN", "OdooVerificationError"),
            (RuntimeError("unrelated error mentioning timeout word"), "FAILED", "RuntimeError"),
        ]
        for exc, expected_outcome, expected_type in cases:
            with self.subTest(exc=type(exc).__name__):
                dynamic_tool = DiscoveredTool(
                    name="custom_create_item",
                    description="[custom] Create an item",
                    input_schema={
                        "type": "object",
                        "properties": {"title": {"type": "string"}},
                        "required": ["title"],
                    },
                    connection_name="custom_mcp",
                    is_read_only=False,
                    version="1.0.0",
                )

                def _fail(*_args, _exc=exc):
                    raise _exc

                mcp = FakeMCPManager([dynamic_tool], write_impl=_fail)
                llm = FakeLLM(
                    [
                        json.dumps(
                            {
                                "action": "tool",
                                "tool": "custom_create_item",
                                "arguments": {"title": "Widget"},
                                "message": "",
                            }
                        )
                    ]
                )
                agent = ConversationalAgent(self.Session, llm=llm, mcp_manager=mcp, signing_key=TEST_KEY)
                conv = agent.conversations.create("cli-user")
                pending = agent.handle_turn(
                    conversation_id=conv.id,
                    user_id="cli-user",
                    user_request="create item Widget",
                )
                done = agent.resume_write(
                    conversation_id=conv.id,
                    execution_id=pending["execution_id"],
                    approval_id=pending["approval"]["approval_id"],
                    decision="APPROVED",
                    approver_user_id="cli-approver",
                    user_request="create item Widget",
                )
                self.assertEqual(done["outcome"], expected_outcome)
                self.assertEqual(done["error_type"], expected_type)
                expected_status = "UNKNOWN" if expected_outcome == "UNKNOWN" else "FAILED"
                self.assertEqual(done["status"], expected_status)
                with self.Session() as session:
                    op = session.query(Operation).filter(Operation.execution_id == pending["execution_id"]).one()
                    inv = (
                        session.query(ToolInvocation)
                        .filter(ToolInvocation.execution_id == pending["execution_id"])
                        .one()
                    )
                    self.assertEqual(op.state, expected_outcome)
                    self.assertEqual(inv.outcome, expected_outcome)

    def test_precondition_checker_voids_stale_state_edits_stock_and_price(self):
        # 1. Non-draft sales order
        res_state = recheck_write_preconditions(
            lambda _t, _a: {"order": {"id": 12, "state": "sale"}},
            {"selected_tool": "update_draft_sales_order", "tool_arguments": {"order_id": 12}, "preconditions": {}},
        )
        self.assertFalse(res_state["ok"])
        self.assertIn("no longer draft", res_state["reason"])

        # 2. Concurrent field edit on contact
        res_edit = recheck_write_preconditions(
            lambda _t, _a: {"contact": {"id": 5, "phone": "999-000"}},
            {
                "selected_tool": "update_contact",
                "tool_arguments": {"contact_id": 5, "phone": "111-222"},
                "preconditions": {"previous_values": {"phone": "000-111"}},
            },
        )
        self.assertFalse(res_edit["ok"])
        self.assertIn("phone", res_edit["reason"])

        # 3. PO stock recovered above threshold
        res_stock = recheck_write_preconditions(
            lambda _t, _a: {"product": {"id": 7, "virtual_available": 25.0}},
            {
                "selected_tool": "create_draft_purchase_order",
                "tool_arguments": {"vendor_id": 3, "lines": [{"product_id": 7, "quantity": 5, "unit_price": 10.0}]},
                "preconditions": {"expected_min_qty": 10.0},
            },
        )
        self.assertFalse(res_stock["ok"])
        self.assertIn("forecast stock", res_stock["reason"])

        # 4. PO vendor price changed
        def _price_read(tool_name: str, _args: dict):
            if tool_name == "get_product":
                return {"product": {"id": 7, "virtual_available": 2.0}}
            return {"vendors": [{"partner_id": [3, "Acme"], "price": 15.0}]}

        res_price = recheck_write_preconditions(
            _price_read,
            {
                "selected_tool": "create_draft_purchase_order",
                "tool_arguments": {"vendor_id": 3, "lines": [{"product_id": 7, "quantity": 5, "unit_price": 10.0}]},
                "preconditions": {"expected_min_qty": 10.0, "vendor_list_prices": {"7": "10.0"}},
            },
        )
        self.assertFalse(res_price["ok"])
        self.assertIn("price", res_price["reason"])

        # 5. PO preconditions still valid
        def _valid_read(tool_name: str, _args: dict):
            if tool_name == "get_product":
                return {"product": {"id": 7, "virtual_available": 2.0}}
            return {"vendors": [{"partner_id": [3, "Acme"], "price": 10.0}]}

        res_ok = recheck_write_preconditions(
            _valid_read,
            {
                "selected_tool": "create_draft_purchase_order",
                "tool_arguments": {"vendor_id": 3, "lines": [{"product_id": 7, "quantity": 5, "unit_price": 10.0}]},
                "preconditions": {"expected_min_qty": 10.0, "vendor_list_prices": {"7": "10.0"}},
            },
        )
        self.assertTrue(res_ok["ok"])

    def test_assistant_and_bridge_void_stale_write_via_shared_helpers(self):
        odoo = Mock()
        # Recheck reads contact #5 and sees concurrent change ("111" -> "999")
        odoo.call.return_value = [{"id": 5, "name": "Acme", "phone": "999"}]
        bridge = AgentExecutionBridge(
            self.Session,
            odoo_client=odoo,
            signing_key=TEST_KEY,
        )
        started = bridge.start(
            requesting_user_id="cli-user",
            user_request="update contact 5 phone to 222",
            selected_tool="update_contact",
            tool_arguments={"contact_id": 5, "phone": "222"},
            preconditions={"previous_values": {"phone": "111"}},
        )
        self.assertEqual(started["status"], "AWAITING_APPROVAL")
        resumed = bridge.resume_after_approval(
            execution_id=started["execution_id"],
            approval_id=started["approval"]["approval_id"],
            decision="APPROVED",
            approver_user_id="cli-approver",
        )
        self.assertEqual(resumed["status"], "FAILED")
        self.assertEqual(resumed["outcome"], "VOIDED")
        with self.Session() as session:
            op = session.query(Operation).filter(Operation.execution_id == started["execution_id"]).one()
            ex = session.get(Execution, started["execution_id"])
            self.assertEqual(op.state, "VOIDED")
            self.assertEqual(ex.state, "FAILED")

    def test_start_write_execution_handles_missing_interrupt_without_keyerror(self):
        dynamic_tool = DiscoveredTool(
            name="custom_write_tool",
            description="[custom] Write",
            input_schema={"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]},
            connection_name="custom_mcp",
            is_read_only=False,
            version="1.0.0",
        )
        agent = ConversationalAgent(
            self.Session,
            llm=FakeLLM([]),
            mcp_manager=FakeMCPManager([dynamic_tool]),
            signing_key=TEST_KEY,
        )
        conv = agent.conversations.create("cli-user")
        out = agent._start_write_execution(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="create widget",
            tool=dynamic_tool,
            arguments={},  # Missing required 'title' causes policy_check to exit without __interrupt__
            observations=[],
        )
        self.assertEqual(out["status"], "BLOCKED")
        with self.Session() as session:
            ex = session.get(Execution, out["execution_id"])
            self.assertEqual(ex.state, "FAILED")
