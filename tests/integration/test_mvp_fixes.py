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


class MCPSingleUseTokenTests(unittest.TestCase):
    def _make_contact_token(self, exec_id: str = "exec-single-1"):
        from agent_erp.security.approval_context import issue_approval_token

        args = {"name": "Once Corp", "is_company": True}
        token = issue_approval_token(
            TEST_KEY,
            execution_id=exec_id,
            requesting_user_id="cli-user",
            mapped_odoo_identity="odoo-user",
            approval_id=f"appr-{exec_id}",
            arguments=args,
            tool_name="create_contact",
            tool_version="1.0.0",
        )
        return args, token

    def test_token_cannot_be_reused_concurrently_or_after_restart(self):
        import asyncio
        import tempfile
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path

        from mcp import Client
        from sqlalchemy import create_engine as sa_create_engine
        from sqlalchemy.orm import sessionmaker as sa_sessionmaker

        from agent_erp.mcp.server import SQLAlchemyUsedTokenStore, build_mcp_server

        with tempfile.TemporaryDirectory() as tmp:
            db_url = f"sqlite:///{Path(tmp) / 'tokens.db'}"
            engine_a = sa_create_engine(db_url, connect_args={"check_same_thread": False})
            store_a = SQLAlchemyUsedTokenStore(sa_sessionmaker(bind=engine_a, expire_on_commit=False))
            store_a.ensure_schema()

            odoo = Mock()
            odoo.call.side_effect = [[101], [{"id": 101, "name": "Once Corp", "is_company": True}]]
            server_a = build_mcp_server(odoo, TEST_KEY, token_store=store_a)
            args, token = self._make_contact_token("exec-concurrent")

            def invoke_once(_i: int):
                async def _run():
                    async with Client(server_a) as client:
                        return await client.call_tool("create_contact", {"approval_token": token, **args})

                return asyncio.run(_run())

            with ThreadPoolExecutor(max_workers=5) as pool:
                results = list(pool.map(invoke_once, range(5)))

            succeeded = [r for r in results if not r.is_error]
            failed = [r for r in results if r.is_error]
            self.assertEqual(len(succeeded), 1)
            self.assertEqual(len(failed), 4)
            self.assertEqual(odoo.call.call_count, 2)  # create + verify read once
            engine_a.dispose()

            # Simulate server restart with a brand new engine/store/server pointing at the same DB
            engine_b = sa_create_engine(db_url, connect_args={"check_same_thread": False})
            store_b = SQLAlchemyUsedTokenStore(sa_sessionmaker(bind=engine_b, expire_on_commit=False))
            store_b.ensure_schema()
            odoo_b = Mock()
            server_b = build_mcp_server(odoo_b, TEST_KEY, token_store=store_b)

            async def _replay():
                async with Client(server_b) as client:
                    return await client.call_tool("create_contact", {"approval_token": token, **args})

            replay_res = asyncio.run(_replay())
            self.assertTrue(replay_res.is_error)
            self.assertIn("already been used", str(replay_res.content).lower())
            odoo_b.call.assert_not_called()
            engine_b.dispose()


class CheckpointTokenScrubTests(unittest.TestCase):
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

    def test_approval_token_is_never_persisted_in_checkpoints_or_writes(self):
        from agent_erp.database.models import AgentCheckpoint, AgentCheckpointWrite

        odoo = Mock()
        odoo.call.side_effect = [[55], [{"id": 55, "name": "NoLeak Corp", "is_company": True}]]
        llm = FakeLLM(
            [
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "create_contact",
                        "arguments": {"name": "NoLeak Corp", "is_company": True},
                    }
                )
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        pending = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="create company contact NoLeak Corp",
        )
        done = agent.resume_write(
            conversation_id=conv.id,
            execution_id=pending["execution_id"],
            approval_id=pending["approval"]["approval_id"],
            decision="APPROVED",
            approver_user_id="cli-approver",
            user_request="create company contact NoLeak Corp",
        )
        self.assertEqual(done["status"], "COMPLETED")
        self.assertEqual(done["outcome"], "SUCCEEDED")

        with self.Session() as session:
            blobs = []
            for row in session.query(AgentCheckpoint).all():
                blobs.extend([row.checkpoint_blob, row.metadata_blob])
            for row in session.query(AgentCheckpointWrite).all():
                blobs.append(row.value_blob)
        self.assertTrue(len(blobs) > 0)
        for blob in blobs:
            self.assertNotIn(b"eyJ", blob)
            self.assertNotIn(b"_pending_token", blob)
            self.assertNotIn(b"approval_token", blob)


class MCPUnknownOutcomeTests(unittest.TestCase):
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

    def test_mcp_preserves_structured_unknown_error_types_end_to_end(self):
        from agent_erp.integrations.odoo.client import (
            OdooTimeoutError,
            OdooUnknownOutcomeError,
            OdooVerificationError,
        )
        from agent_erp.mcp.manager import MCPConnection, MCPConnectionManager
        from agent_erp.mcp.server import build_mcp_server

        cases = [
            (OdooTimeoutError("write timed out"), "UNKNOWN", "OdooTimeoutError"),
            (OdooUnknownOutcomeError("dropped after send"), "UNKNOWN", "OdooUnknownOutcomeError"),
            (OdooVerificationError("readback mismatch"), "UNKNOWN", "OdooVerificationError"),
            (RuntimeError("unrelated error mentioning timeout word"), "FAILED", "RuntimeError"),
        ]
        for exc, expected_outcome, expected_type in cases:
            with self.subTest(exc=type(exc).__name__):
                odoo = Mock()
                odoo.call.side_effect = exc
                server = build_mcp_server(odoo, TEST_KEY)
                manager = MCPConnectionManager([MCPConnection(name="odoo", target=server)])
                llm = FakeLLM(
                    [
                        json.dumps(
                            {
                                "action": "tool",
                                "tool": "create_contact",
                                "arguments": {"name": "Maybe Corp"},
                            }
                        )
                    ]
                )
                agent = ConversationalAgent(self.Session, llm=llm, mcp_manager=manager, signing_key=TEST_KEY)
                conv = agent.conversations.create("cli-user")
                pending = agent.handle_turn(
                    conversation_id=conv.id,
                    user_id="cli-user",
                    user_request="create contact Maybe Corp",
                )
                done = agent.resume_write(
                    conversation_id=conv.id,
                    execution_id=pending["execution_id"],
                    approval_id=pending["approval"]["approval_id"],
                    decision="APPROVED",
                    approver_user_id="cli-approver",
                    user_request="create contact Maybe Corp",
                )
                self.assertEqual(done["outcome"], expected_outcome)
                self.assertEqual(done["error_type"], expected_type)
                self.assertEqual(odoo.call.call_count, 1)  # never auto-retried

    def test_odoo_client_write_remote_disconnect_is_unknown_and_never_retried(self):
        import http.client
        from unittest.mock import patch

        from agent_erp.integrations.odoo.client import OdooClient, OdooUnknownOutcomeError

        client = OdooClient("http://127.0.0.1:8069", "key", "db")
        with patch("urllib.request.urlopen", side_effect=http.client.RemoteDisconnected("closed")) as mock_open:
            with self.assertRaises(OdooUnknownOutcomeError):
                client.call("res.partner", "create", {"vals_list": [{"name": "Drop Corp"}]})
            self.assertEqual(mock_open.call_count, 1)


class VendorPricePreconditionTests(unittest.TestCase):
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

    def test_negotiated_unit_price_does_not_void_when_vendor_list_price_unchanged(self):
        from agent_erp.agent.preconditions import recheck_write_preconditions

        # Vendor list price was 10.0 at approval time; user deliberately offered 8.0.
        # Live vendor list price is still 10.0 -> approval must stay VALID!
        ok = recheck_write_preconditions(
            lambda _t, _a: {"vendors": [{"partner_id": [3, "Acme"], "price": 10.0}]},
            {
                "selected_tool": "create_draft_purchase_order",
                "tool_arguments": {"vendor_id": 3, "lines": [{"product_id": 7, "quantity": 5, "unit_price": 8.0}]},
                "preconditions": {"vendor_list_prices": {"7": "10.0"}},
            },
        )
        self.assertTrue(ok["ok"])

        # Vendor list price changed from 10.0 to 12.0 -> VOID!
        voided = recheck_write_preconditions(
            lambda _t, _a: {"vendors": [{"partner_id": [3, "Acme"], "price": 12.0}]},
            {
                "selected_tool": "create_draft_purchase_order",
                "tool_arguments": {"vendor_id": 3, "lines": [{"product_id": 7, "quantity": 5, "unit_price": 8.0}]},
                "preconditions": {"vendor_list_prices": {"7": "10.0"}},
            },
        )
        self.assertFalse(voided["ok"])
        self.assertIn("10.0", voided["reason"])
        self.assertIn("12.0", voided["reason"])

    def test_assistant_saves_vendor_list_price_at_approval_time(self):
        def _odoo_call(model: str, _method: str, _payload: dict):
            if model == "product.supplierinfo":
                return [{"id": 1, "partner_id": [3, "Acme"], "price": 10.0, "min_qty": 1, "delay": 2}]
            if model == "res.partner":
                return [{"id": 3, "name": "Acme"}]
            if model == "product.product":
                return [{"id": 7, "name": "Bolt"}]
            return []

        odoo = Mock()
        odoo.call.side_effect = _odoo_call
        llm = FakeLLM(
            [
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "create_draft_purchase_order",
                        "arguments": {
                            "vendor_id": 3,
                            "company_id": 1,
                            "currency_id": 1,
                            "lines": [{"product_id": 7, "uom_id": 1, "quantity": 5, "unit_price": 8.0}],
                        },
                    }
                )
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        out = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="create draft PO vendor 3 company 1 currency 1 product 7 uom 1 qty 5 price 8",
        )
        self.assertEqual(out["status"], "AWAITING_APPROVAL")
        self.assertEqual(out["approval"]["preconditions"]["vendor_list_prices"], {"7": "10.0"})


class StockPreconditionTests(unittest.TestCase):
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

    def test_replenishment_proposal_sets_expected_min_qty(self):
        from agent_erp.agent.deterministic_purchase import calculate_replenishment_proposal

        proposal = calculate_replenishment_proposal(
            low_stock_product={"id": 42, "qty_forecast": 3, "reordering_min_qty": 10, "reordering_max_qty": 25},
            vendor_options=[
                {
                    "partner_id": [10, "Acme"],
                    "price": 5.0,
                    "min_qty": 1,
                    "delay": 2,
                    "uom_id": [1, "Units"],
                    "currency_id": [1, "USD"],
                }
            ],
        )
        self.assertEqual(proposal["preconditions"]["expected_min_qty"], "10")

    def test_assistant_sets_expected_min_qty_from_low_stock_observation(self):
        def _odoo_call(model: str, _method: str, _payload: dict):
            if model == "stock.warehouse.orderpoint":
                return [
                    {
                        "id": 1,
                        "product_id": [7, "Bolt"],
                        "product_min_qty": 10.0,
                        "product_max_qty": 25.0,
                        "qty_forecast": 2.0,
                        "warehouse_id": [1, "WH"],
                        "location_id": [8, "WH/Stock"],
                    }
                ]
            if model == "product.product":
                return [
                    {
                        "id": 7,
                        "name": "Bolt",
                        "virtual_available": 2.0,
                        "qty_available": 2.0,
                        "free_qty": 2.0,
                        "uom_id": [1, "Units"],
                        "default_code": "BOLT",
                    }
                ]
            if model == "product.supplierinfo":
                return [{"id": 1, "partner_id": [3, "Acme"], "price": 10.0, "min_qty": 1, "delay": 2}]
            if model == "res.partner":
                return [{"id": 3, "name": "Acme"}]
            return []

        odoo = Mock()
        odoo.call.side_effect = _odoo_call
        llm = FakeLLM(
            [
                json.dumps({"action": "tool", "tool": "list_low_stock_products", "arguments": {}}),
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "create_draft_purchase_order",
                        "arguments": {
                            "vendor_id": 3,
                            "company_id": 1,
                            "currency_id": 1,
                            "lines": [{"product_id": 7, "uom_id": 1, "quantity": 23, "unit_price": 10.0}],
                        },
                    }
                ),
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        out = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="check low stock and draft a purchase order for Bolt from vendor 3",
        )
        self.assertEqual(out["status"], "AWAITING_APPROVAL")
        self.assertEqual(float(out["approval"]["preconditions"]["expected_min_qty"]), 10.0)


class UpdateGettersCoverageTests(unittest.TestCase):
    def test_every_update_tool_has_getter_returning_all_editable_fields(self):
        from agent_erp.agent.preconditions import UPDATE_GETTERS
        from agent_erp.integrations.odoo.apps import (
            calendar,
            contacts,
            expenses,
            hr,
            inventory,
            manufacturing,
            projects,
            recruitment,
            sales,
        )
        from agent_erp.tools.registry import TOOL_REGISTRY

        getter_fields = {
            "get_contact": set(contacts.CONTACT_FIELDS),
            "get_sales_order": set(sales.SALE_ORDER_FIELDS),
            "get_manufacturing_order": set(manufacturing.MO_FIELDS),
            "get_project_task": set(projects.TASK_FIELDS),
            "get_expense": set(expenses.EXPENSE_FIELDS),
            "get_applicant": set(recruitment.APPLICANT_FIELDS),
            "get_employee": set(hr.EMPLOYEE_FIELDS),
            "get_calendar_event": set(calendar.EVENT_FIELDS),
            "get_product_template": set(inventory.PRODUCT_FIELDS),
            "get_job_position": set(recruitment.JOB_FIELDS),
        }

        update_tools = [name for name in TOOL_REGISTRY if name.startswith("update_")]
        self.assertIn("update_product", update_tools)
        self.assertIn("update_job_position", update_tools)
        for tool_name in update_tools:
            with self.subTest(tool=tool_name):
                self.assertIn(tool_name, UPDATE_GETTERS)
                getter_name, id_param = UPDATE_GETTERS[tool_name]
                self.assertIn(getter_name, TOOL_REGISTRY)
                self.assertIn(getter_name, getter_fields)
                editable = set(TOOL_REGISTRY[tool_name].input_schema["properties"]) - {id_param}
                missing = editable - getter_fields[getter_name]
                self.assertEqual(missing, set(), f"{getter_name} missing editable fields for {tool_name}: {missing}")

    def test_product_and_job_position_precondition_voids_on_concurrent_change(self):
        from agent_erp.agent.preconditions import recheck_write_preconditions

        prod_res = recheck_write_preconditions(
            lambda _t, _a: {"product": {"id": 4, "list_price": 25.0}},
            {
                "selected_tool": "update_product",
                "tool_arguments": {"product_template_id": 4, "list_price": 30.0},
                "preconditions": {"previous_values": {"list_price": 20.0}},
            },
        )
        self.assertFalse(prod_res["ok"])
        self.assertIn("list_price", prod_res["reason"])

        job_res = recheck_write_preconditions(
            lambda _t, _a: {"position": {"id": 9, "no_of_recruitment": 5}},
            {
                "selected_tool": "update_job_position",
                "tool_arguments": {"job_id": 9, "no_of_recruitment": 3},
                "preconditions": {"previous_values": {"no_of_recruitment": 2}},
            },
        )
        self.assertFalse(job_res["ok"])
        self.assertIn("no_of_recruitment", job_res["reason"])


class FieldClearingTests(unittest.TestCase):
    def test_coerce_keeps_empty_string_for_optional_update_field_only(self):
        from agent_erp.agent.assistant import _coerce_args_from_schema
        from agent_erp.tools.registry import TOOL_REGISTRY

        update_schema = TOOL_REGISTRY["update_contact"].input_schema
        cleaned, _notes = _coerce_args_from_schema(
            update_schema,
            {"contact_id": 5, "phone": ""},
            allow_empty_strings=True,
        )
        self.assertEqual(cleaned, {"contact_id": 5, "phone": ""})

        # Create still drops empty optional strings
        create_schema = TOOL_REGISTRY["create_contact"].input_schema
        cleaned_create, _ = _coerce_args_from_schema(
            create_schema,
            {"name": "Acme", "phone": ""},
            allow_empty_strings=False,
        )
        self.assertEqual(cleaned_create, {"name": "Acme"})

    def test_approval_card_shows_old_to_empty(self):
        import io
        from contextlib import redirect_stdout

        from agent_erp.cli.ui import print_approval_card

        approval = {
            "tool_name": "update_contact",
            "approval_id": "appr-clear",
            "arguments": {"contact_id": 5, "phone": ""},
            "preconditions": {
                "resolved_names": {"contact_id": "Acme"},
                "previous_values": {"phone": "555-0100"},
                "provenance": {"contact_id": "user message", "phone": "user message"},
            },
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            print_approval_card("exec-clear", approval)
        self.assertIn("555-0100 -> (empty)", buf.getvalue())

    def test_verify_saved_values_accepts_odoo_false_for_cleared_string(self):
        from agent_erp.integrations.odoo.apps.common import update_and_verify

        odoo = Mock()
        odoo.call.side_effect = [True, [{"id": 5, "name": "Acme", "phone": False}]]
        record = update_and_verify(odoo, "res.partner", 5, {"phone": ""}, ["id", "name", "phone"])
        self.assertIs(record["phone"], False)


class OrderLineProductNameTests(unittest.TestCase):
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

    def test_purchase_and_sales_order_lines_show_product_names_on_card(self):
        import io
        from contextlib import redirect_stdout

        from agent_erp.cli.ui import print_approval_card

        odoo = Mock()
        agent = ConversationalAgent(self.Session, llm=FakeLLM(), odoo_client=odoo, signing_key=TEST_KEY)
        tool_map = agent._tool_map()
        observations = [
            {"tool": "search_contacts", "result": {"contacts": [{"id": 5, "name": "Acme Vendor"}]}},
            {
                "tool": "search_products",
                "result": {
                    "products": [
                        {"id": 5, "name": "Steel Bolt M8"},
                        {"id": 9, "name": "Hex Nut M8"},
                    ]
                },
            },
        ]
        args = {
            "vendor_id": 5,
            "company_id": 1,
            "currency_id": 1,
            "lines": [
                {"product_id": 5, "uom_id": 1, "quantity": 10, "unit_price": 2.5},
                {"product_id": 9, "uom_id": 1, "quantity": 20, "unit_price": 1.0},
            ],
        }
        resolved = agent._resolve_record_names(
            tool_name="create_draft_purchase_order",
            arguments=args,
            observations=observations,
            tool_map=tool_map,
        )
        self.assertEqual(resolved["vendor_id"], "Acme Vendor")
        self.assertEqual(resolved["lines[0].product_id"], "Steel Bolt M8")
        self.assertEqual(resolved["lines[1].product_id"], "Hex Nut M8")

        buf = io.StringIO()
        with redirect_stdout(buf):
            print_approval_card(
                "exec-po",
                {
                    "tool_name": "create_draft_purchase_order",
                    "approval_id": "appr-po",
                    "arguments": args,
                    "preconditions": {"resolved_names": resolved},
                },
            )
        rendered = buf.getvalue()
        self.assertIn("Acme Vendor", rendered)
        self.assertIn("Steel Bolt M8", rendered)
        self.assertIn("Hex Nut M8", rendered)
        odoo.call.assert_not_called()
