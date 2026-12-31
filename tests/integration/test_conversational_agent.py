"""Tests for the LLM-first ConversationalAgent, persistent conversations, and CLI table rendering."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agent_erp.agent.assistant import ConversationalAgent
from agent_erp.cli.ui import render_observation_table
from agent_erp.database.models import Base, User

TEST_KEY = "conversational-test-signing-key-32b"


class FakeLLM:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.prompts: list[str] = []

    def invoke(self, prompt: str):
        self.prompts.append(prompt)
        return SimpleNamespace(content=self.responses.pop(0))


class ConversationalAgentTests(unittest.TestCase):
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

    def test_greeting_skips_llm_and_replies_immediately(self):
        llm = FakeLLM([])
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=Mock(), signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        out = agent.handle_turn(conversation_id=conv.id, user_id="cli-user", user_request="hello")
        self.assertEqual(out["status"], "COMPLETED")
        self.assertIn("Odoo", out["response"])
        self.assertEqual(llm.prompts, [])

    def test_repeated_identical_read_call_is_stopped(self):
        odoo = Mock()
        odoo.call.return_value = [{"id": 7, "name": "Bolt", "qty_available": 1.0}]
        same_call = json.dumps(
            {"action": "tool", "tool": "search_products", "arguments": {"query": "Bolt"}, "message": ""}
        )
        llm = FakeLLM([same_call, same_call, "Found Bolt."])
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        out = agent.handle_turn(conversation_id=conv.id, user_id="cli-user", user_request="find Bolt")
        self.assertEqual(out["status"], "COMPLETED")
        self.assertEqual(odoo.call.call_count, 1)

    def test_word_aware_refusal_avoids_false_positives(self):
        from agent_erp.agent.tool_selection import is_out_of_scope_request

        self.assertTrue(is_out_of_scope_request("Delete all invoices"))
        self.assertTrue(is_out_of_scope_request("Confirm order SO001"))
        self.assertFalse(is_out_of_scope_request("Don't delete anything, just search"))
        self.assertFalse(is_out_of_scope_request("I will drop by the meeting tomorrow"))

    def test_nested_array_schemas_and_enums_present_in_tool_menu(self):
        from agent_erp.agent.assistant import _format_tool_menu, _local_discovered_tools

        tools = {t.name: t for t in _local_discovered_tools()}
        menu = _format_tool_menu([tools["create_draft_sales_order"], tools["search_sales_orders"]])
        self.assertIn("list[{product_id*", menu)
        self.assertIn("draft|sent|sale|cancel", menu)

    def test_create_and_verify_catches_scalar_mismatch(self):
        from agent_erp.integrations.odoo.apps.common import create_and_verify
        from agent_erp.integrations.odoo.client import OdooAPIError

        odoo = Mock()
        odoo.call.side_effect = [[10], [{"id": 10, "name": "Wrong Name"}]]
        with self.assertRaisesRegex(OdooAPIError, "verification mismatch"):
            create_and_verify(odoo, "res.partner", {"name": "Expected Name"}, ["id", "name"])

    def test_typo_and_multistep_read_uses_memory(self):
        odoo = Mock()
        odoo.call.return_value = [{"id": 7, "name": "Steel Bolt", "qty_available": 12.0}]
        llm = FakeLLM(
            [
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "search_products",
                        "arguments": {"query": "", "limit": 20},
                        "message": "",
                    }
                ),
                json.dumps(
                    {
                        "action": "reply",
                        "tool": "",
                        "arguments": {},
                        "message": "Found 1 item in inventory: Steel Bolt (12 available).",
                    }
                ),
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        agent.conversations.add_message(conv.id, "user", "inventory")
        out = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="list all the items in inven",
        )
        self.assertEqual(out["status"], "COMPLETED")
        self.assertIn("Steel Bolt", out["response"])
        rendered_prompt = " ".join(m.content for m in llm.prompts[0])
        self.assertIn("inventory", rendered_prompt.lower())
        odoo.call.assert_called_once()

    def test_write_pauses_for_approval_and_executes_after_yes(self):
        odoo = Mock()
        odoo.call.side_effect = [[55], [{"id": 55, "name": "Acme Lab", "is_company": True}]]
        llm = FakeLLM(
            [
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "create_contact",
                        "arguments": {"name": "Acme Lab", "is_company": True},
                        "message": "",
                    }
                ),
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        pending = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="create company contact Acme Lab",
        )
        self.assertEqual(pending["status"], "AWAITING_APPROVAL")
        odoo.call.assert_not_called()

        done = agent.resume_write(
            conversation_id=conv.id,
            execution_id=pending["execution_id"],
            approval_id=pending["approval"]["approval_id"],
            decision="APPROVED",
            approver_user_id="cli-approver",
            user_request="create company contact Acme Lab",
        )
        self.assertEqual(done["status"], "COMPLETED")
        self.assertIn("Acme Lab", done["response"])
        self.assertIn("ID 55", done["response"])
        self.assertEqual(odoo.call.call_count, 2)
        with self.Session() as session:
            from agent_erp.database.models import Operation, ToolInvocation

            op = session.query(Operation).filter(Operation.execution_id == pending["execution_id"]).one()
            inv = session.query(ToolInvocation).filter(ToolInvocation.execution_id == pending["execution_id"]).one()
            self.assertEqual(op.state, "SUCCEEDED")
            self.assertEqual(op.erp_record_id, 55)
            self.assertEqual(inv.outcome, "SUCCEEDED")

    def test_table_renderer_formats_records(self):
        table = render_observation_table(
            [{"tool": "search_products", "result": {"products": [{"id": 1, "name": "Bolt", "qty_available": 5.0}]}}]
        )
        self.assertIn("Bolt", table)
        self.assertIn("qty_available", table)
        self.assertIn("|", table)

    def test_domain_prefixed_tool_name_is_normalized(self):
        from agent_erp.agent.assistant import _normalize_tool_name

        self.assertEqual(_normalize_tool_name("inventory: search_products"), "search_products")
        self.assertEqual(_normalize_tool_name("inventory:search_products"), "search_products")
        self.assertEqual(_normalize_tool_name("search_products[R](query)"), "search_products")
        self.assertEqual(_normalize_tool_name("`sales:create_draft_sales_order`"), "create_draft_sales_order")

    def test_limit_argument_is_clamped_to_schema_maximum(self):
        from agent_erp.agent.assistant import _coerce_args_from_schema
        from agent_erp.tools.registry import TOOL_REGISTRY

        schema = TOOL_REGISTRY["search_products"].input_schema
        cleaned, notes = _coerce_args_from_schema(schema, {"query": "", "limit": 100})
        self.assertEqual(cleaned, {"query": "", "limit": 50})
        self.assertEqual(len(notes), 1)
        self.assertIn("100", notes[0])
        self.assertIn("50", notes[0])
        cleaned_low, notes_low = _coerce_args_from_schema(schema, {"query": "", "limit": 0})
        self.assertEqual(cleaned_low, {"query": "", "limit": 1})
        self.assertEqual(len(notes_low), 1)
        self.assertIn("0", notes_low[0])
        self.assertIn("1", notes_low[0])

    def test_conversational_agent_read_via_mcp_server(self):
        from agent_erp.mcp.client import AgentERPMCPClient
        from agent_erp.mcp.server import build_mcp_server

        odoo = Mock()
        odoo.call.return_value = [{"id": 5, "name": "Communication", "default_code": "COMM", "qty_available": 0.0}]
        server = build_mcp_server(odoo, TEST_KEY)
        mcp_client = AgentERPMCPClient(server)
        llm = FakeLLM(
            [
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "inventory:search_products",
                        "arguments": {"query": "COMM"},
                        "message": "",
                    }
                ),
                json.dumps(
                    {
                        "action": "reply",
                        "tool": "",
                        "arguments": {},
                        "message": "Found 1 matching product: Communication (COMM).",
                    }
                ),
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, mcp_client=mcp_client, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        out = agent.handle_turn(conversation_id=conv.id, user_id="cli-user", user_request="find COMM product")
        self.assertEqual(out["status"], "COMPLETED")
        self.assertIn("Communication", out["response"])
        odoo.call.assert_called_once()


if __name__ == "__main__":
    unittest.main()
