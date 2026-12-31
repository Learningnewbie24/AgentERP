"""Targeted tests for AgentERP single-user MVP fixes (items 1-12)."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agent_erp.agent.assistant import ConversationalAgent
from agent_erp.database.models import Base, User

TEST_KEY = "mvp-fixes-test-signing-key-32byte"


class FakeLLM:
    def __init__(self, responses: list[str] | None = None) -> None:
        self.responses = list(responses or [])

    def invoke(self, _messages: object):
        return SimpleNamespace(content=self.responses.pop(0))


class RecordNameResolutionTests(unittest.TestCase):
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

    def test_overlapping_ids_resolve_by_record_type_never_id_alone(self):
        odoo = Mock()
        agent = ConversationalAgent(self.Session, llm=FakeLLM(), odoo_client=odoo, signing_key=TEST_KEY)
        tool_map = agent._tool_map()
        observations = [
            {
                "tool": "search_contacts",
                "result": {"tool": "search_contacts", "contacts": [{"id": 5, "name": "Acme Corp"}]},
            },
            {
                "tool": "search_products",
                "result": {"tool": "search_products", "products": [{"id": 5, "name": "Steel Bolt"}]},
            },
            {
                "tool": "search_sales_orders",
                "result": {"tool": "search_sales_orders", "orders": [{"id": 7, "name": "SO0007"}]},
            },
            {
                "tool": "search_manufacturing_orders",
                "result": {"tool": "search_manufacturing_orders", "orders": [{"id": 7, "name": "WH/MO/00007"}]},
            },
        ]

        contact_names = agent._resolve_record_names(
            tool_name="update_contact",
            arguments={"contact_id": 5, "phone": "555-0100"},
            observations=observations,
            tool_map=tool_map,
        )
        self.assertEqual(contact_names, {"contact_id": "Acme Corp"})

        product_names = agent._resolve_record_names(
            tool_name="create_draft_sales_order",
            arguments={"partner_id": 5, "company_id": 5, "currency_id": 5},
            observations=observations,
            tool_map=tool_map,
        )
        # company_id and currency_id have unknown lookup types -> must NOT borrow Acme Corp or Steel Bolt!
        self.assertEqual(product_names, {"partner_id": "Acme Corp"})

        so_names = agent._resolve_record_names(
            tool_name="update_draft_sales_order",
            arguments={"order_id": 7, "note": "rush"},
            observations=observations,
            tool_map=tool_map,
        )
        self.assertEqual(so_names, {"order_id": "SO0007"})

        mo_names = agent._resolve_record_names(
            tool_name="update_draft_manufacturing_order",
            arguments={"order_id": 7, "origin": "manual"},
            observations=observations,
            tool_map=tool_map,
        )
        self.assertEqual(mo_names, {"order_id": "WH/MO/00007"})

        # Ambiguous tool with order_id -> show only the ID (no lookup, no wrong name)
        unknown_order = agent._resolve_record_names(
            tool_name="custom_order_tool",
            arguments={"order_id": 7},
            observations=observations,
            tool_map=tool_map,
        )
        self.assertEqual(unknown_order, {})
        odoo.call.assert_not_called()

    def test_order_id_fallback_fetches_matching_order_type(self):
        odoo = Mock()
        odoo.call.return_value = [{"id": 12, "name": "WH/MO/00012", "state": "draft"}]
        agent = ConversationalAgent(self.Session, llm=FakeLLM(), odoo_client=odoo, signing_key=TEST_KEY)
        tool_map = agent._tool_map()

        mo_names = agent._resolve_record_names(
            tool_name="update_draft_manufacturing_order",
            arguments={"order_id": 12, "origin": "restock"},
            observations=[],
            tool_map=tool_map,
        )
        self.assertEqual(mo_names, {"order_id": "WH/MO/00012"})
        odoo.call.assert_called_once()
        self.assertEqual(odoo.call.call_args.args[0], "mrp.production")

    def test_sales_order_lines_do_not_pollute_order_name_lookup(self):
        odoo = Mock()
        agent = ConversationalAgent(self.Session, llm=FakeLLM(), odoo_client=odoo, signing_key=TEST_KEY)
        tool_map = agent._tool_map()
        observations = [
            {
                "tool": "get_sales_order",
                "result": {
                    "tool": "get_sales_order",
                    "order": {"id": 9, "name": "SO0009"},
                    "lines": [{"id": 12, "name": "Line description"}],
                },
            }
        ]
        # id=12 is a sale.order.line, NOT a sale.order!
        odoo.call.return_value = []
        names = agent._resolve_record_names(
            tool_name="update_draft_sales_order",
            arguments={"order_id": 12, "note": "check"},
            observations=observations,
            tool_map=tool_map,
        )
        self.assertEqual(names, {})


class TurnGateRemovalTests(unittest.TestCase):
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

    def test_rename_contact_reaches_approval_without_turn_gate(self):
        odoo = Mock()
        odoo.call.return_value = [{"id": 5, "name": "Alice", "email": "alice@example.com"}]
        llm = FakeLLM(
            [
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "update_contact",
                        "arguments": {"contact_id": 5, "name": "Bob"},
                    }
                )
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        out = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="rename contact 5 to Bob",
        )
        self.assertEqual(out["status"], "AWAITING_APPROVAL")
        self.assertEqual(out["approval"]["tool_name"], "update_contact")
        self.assertEqual(out["approval"]["arguments"], {"contact_id": 5, "name": "Bob"})

    def test_reply_supplying_missing_value_reaches_approval(self):
        odoo = Mock()
        odoo.call.return_value = [{"id": 5, "name": "Alice", "email": "old@example.com"}]
        llm = FakeLLM(
            [
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "update_contact",
                        "arguments": {"contact_id": 5, "email": "bob@example.com"},
                    }
                )
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        agent.conversations.add_message(conv.id, "assistant", "What email address should I set for contact 5?")
        out = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="bob@example.com",
        )
        self.assertEqual(out["status"], "AWAITING_APPROVAL")
        self.assertEqual(out["approval"]["tool_name"], "update_contact")
        self.assertEqual(out["approval"]["arguments"], {"contact_id": 5, "email": "bob@example.com"})


class OdooAddonConstraintTests(unittest.TestCase):
    def test_purchase_order_addon_uses_models_constraint_not_sql_constraints(self):
        from pathlib import Path

        source = Path("odoo_addons/agent_erp_idempotency/models/purchase_order.py").read_text(encoding="utf-8")
        self.assertNotIn("_sql_constraints", source)
        self.assertIn("models.Constraint(", source)
        self.assertIn("unique(x_agent_erp_operation_key)", source)


class MCPAuthTests(unittest.TestCase):
    def test_validate_mcp_server_settings_rejects_missing_secret_and_non_loopback_host(self):
        from agent_erp.mcp.server import validate_mcp_server_settings

        with self.assertRaisesRegex(RuntimeError, "AGENTERP_MCP_AUTH_SECRET"):
            validate_mcp_server_settings(auth_secret="", host="127.0.0.1")
        with self.assertRaisesRegex(RuntimeError, "loopback"):
            validate_mcp_server_settings(auth_secret="s3cr3t", host="0.0.0.0")
        with self.assertRaisesRegex(RuntimeError, "loopback"):
            validate_mcp_server_settings(auth_secret="s3cr3t", host="192.168.1.10")
        with self.assertRaisesRegex(RuntimeError, "loopback"):
            validate_mcp_server_settings(auth_secret="s3cr3t", host="example.com")
        # Valid loopback hosts pass
        validate_mcp_server_settings(auth_secret="s3cr3t", host="127.0.0.1")
        validate_mcp_server_settings(auth_secret="s3cr3t", host="localhost")
        validate_mcp_server_settings(auth_secret="s3cr3t", host="::1")

    def test_http_app_rejects_unauthenticated_and_wrong_secret_and_allows_valid_secret(self):
        import socket
        import threading
        import time

        import uvicorn

        from agent_erp.mcp.client import AgentERPMCPClient
        from agent_erp.mcp.server import build_mcp_http_app, build_mcp_server

        odoo = Mock()
        odoo.call.return_value = [{"id": 1, "name": "Acme"}]
        server = build_mcp_server(odoo, TEST_KEY)
        secret = "test-mcp-bearer-secret-value"
        app = build_mcp_http_app(server, auth_secret=secret, host="127.0.0.1")

        # Bind ephemeral loopback port
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()

        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        uv_server = uvicorn.Server(config)
        thread = threading.Thread(target=uv_server.run, daemon=True)
        thread.start()
        try:
            deadline = time.time() + 5.0
            while not uv_server.started and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(uv_server.started)
            url = f"http://127.0.0.1:{port}/mcp"

            import asyncio

            # Missing/wrong secret -> exact HTTP 401 from middleware, and MCP client fails to connect
            import httpx2
            from mcp.shared.exceptions import MCPError

            r_missing = httpx2.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            self.assertEqual(r_missing.status_code, 401)
            r_wrong = httpx2.post(
                url,
                headers={"Authorization": "Bearer wrong-secret"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            self.assertEqual(r_wrong.status_code, 401)

            with self.assertRaises(ExceptionGroup) as missing_ctx:
                asyncio.run(AgentERPMCPClient(url).list_tools())
            self.assertTrue(missing_ctx.exception.subgroup(MCPError) is not None)

            with self.assertRaises(ExceptionGroup) as wrong_ctx:
                asyncio.run(AgentERPMCPClient(url, auth_secret="wrong-secret").list_tools())
            self.assertTrue(wrong_ctx.exception.subgroup(MCPError) is not None)

            # Valid secret -> list_tools AND read tool succeed
            client = AgentERPMCPClient(url, auth_secret=secret)
            tools = asyncio.run(client.list_tools())
            self.assertIn("search_contacts", [t.name for t in tools])
            res = asyncio.run(client.call_tool("search_contacts", {"query": "Acme"}))
            self.assertFalse(res.is_error)
            odoo.call.assert_called_once()
        finally:
            uv_server.should_exit = True
            thread.join(timeout=5.0)
