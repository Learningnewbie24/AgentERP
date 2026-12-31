"""Tests for dynamic MCP discovery, typed Pydantic MCP schemas, adapter, and relevance filtering."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from agent_erp.mcp.adapter import MCPToolAdapter, filter_relevant_tools
from agent_erp.mcp.manager import MCPConnection, MCPConnectionManager, _read_only_hint
from agent_erp.mcp.server import build_mcp_server
from agent_erp.security.approval_context import issue_approval_token

TEST_KEY = "dynamic-mcp-signing-key-32-chars-long"


class DynamicMCPTests(unittest.TestCase):
    def test_mcp_server_exposes_typed_schemas_and_annotations(self):
        odoo = Mock()
        server = build_mcp_server(odoo, TEST_KEY)
        manager = MCPConnectionManager([MCPConnection(name="odoo", target=server)])
        tools = manager.discover_tools(force_refresh=True)
        self.assertEqual(len(tools), 65)

        by_name = {t.name: t for t in tools}
        # Read tool exposes real parameters (`query`, `active_only`, `limit`), NOT opaque `arguments`
        sp = by_name["search_products"]
        self.assertTrue(sp.is_read_only)
        self.assertIn("query", sp.input_schema.get("properties", {}))
        self.assertNotIn("arguments", sp.input_schema.get("properties", {}))

        # Write tool exposes real parameters + approval_token hidden from LLM schema
        cc = by_name["create_contact"]
        self.assertFalse(cc.is_read_only)
        self.assertIn("name", cc.llm_input_schema.get("properties", {}))
        self.assertNotIn("approval_token", cc.llm_input_schema.get("properties", {}))
        self.assertIn("approval_token", cc.input_schema.get("properties", {}))

        # PO write tool exposes Pydantic nested lines schema
        po = by_name["create_draft_purchase_order"]
        self.assertFalse(po.is_read_only)
        self.assertIn("vendor_id", po.llm_input_schema.get("properties", {}))
        self.assertIn("lines", po.llm_input_schema.get("properties", {}))

    def test_unannotated_tool_fails_safe_as_write(self):
        raw_tool = SimpleNamespace(name="mystery_tool", description="no annotations", annotations=None)
        self.assertFalse(_read_only_hint(raw_tool))

    def test_filter_relevant_tools_narrows_menu(self):
        server = build_mcp_server(Mock(), TEST_KEY)
        manager = MCPConnectionManager([MCPConnection(name="odoo", target=server)])
        discovered = manager.discover_tools(force_refresh=True)
        filtered = filter_relevant_tools(discovered, "list all items in inven", max_tools=12)
        self.assertLessEqual(len(filtered), 12)
        self.assertIn("search_products", [t.name for t in filtered])

    def test_filter_keeps_employee_tools_on_create_and_yes_followup(self):
        server = build_mcp_server(Mock(), TEST_KEY)
        manager = MCPConnectionManager([MCPConnection(name="odoo", target=server)])
        discovered = manager.discover_tools(force_refresh=True)
        top_names = [
            t.name
            for t in filter_relevant_tools(
                discovered,
                "yes",
                history_text="create an employee named Demo user 1 software developer get email from users list",
                max_tools=10,
            )
        ]
        self.assertIn("create_employee", top_names)
        self.assertIn("search_users", top_names)
        self.assertNotIn("create_draft_customer_invoice", top_names)
        self.assertNotIn("create_draft_manufacturing_order", top_names)

    def test_adapter_converts_and_routes_read_and_approved_write(self):
        odoo = Mock()
        odoo.call.side_effect = [
            [{"id": 5, "name": "Communication", "default_code": "COMM", "qty_available": 0.0}],
            [91],
            [{"id": 91, "name": "New Co", "is_company": True}],
        ]
        server = build_mcp_server(odoo, TEST_KEY)
        manager = MCPConnectionManager([MCPConnection(name="odoo", target=server)])
        discovered = {t.name: t for t in manager.discover_tools(force_refresh=True)}
        adapter = MCPToolAdapter(manager)

        lc_read = adapter.convert(discovered["search_products"])
        read_res = lc_read.invoke({"query": "COMM", "limit": 5})
        self.assertEqual(read_res["products"][0]["default_code"], "COMM")

        write_args = {"name": "New Co", "is_company": True}
        token = issue_approval_token(
            TEST_KEY,
            execution_id="exec-dyn",
            requesting_user_id="user-1",
            mapped_odoo_identity="odoo-1",
            approval_id="appr-dyn",
            arguments=write_args,
            tool_name="create_contact",
            tool_version="1.0.0",
        )
        lc_write = adapter.convert(discovered["create_contact"], approval_token=token)
        write_res = lc_write.invoke(write_args)
        self.assertEqual(write_res["status"], "created")
        self.assertEqual(write_res["contact"]["id"], 91)

        # Connection status reports connected + 64 tools
        conns = manager.list_connections()
        self.assertEqual(conns[0]["status"], "connected")
        self.assertEqual(conns[0]["tool_count"], 65)

    def test_friendly_approval_card_rows_compute_total(self):
        from agent_erp.cli.ui import _friendly_rows

        rows = {
            label: value
            for label, value, _note in _friendly_rows(
                {
                    "vendor_id": 10,
                    "lines": [{"product_id": 5, "quantity": 5, "unit_price": 50000}],
                }
            )
        }
        self.assertEqual(rows["Vendor id"], "10")
        self.assertIn("product #5", rows["Line 1"])
        self.assertEqual(rows["Estimated total"], "250,000.00")


if __name__ == "__main__":
    unittest.main()
