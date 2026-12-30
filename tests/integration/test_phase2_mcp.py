import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

from mcp import Client

from agent_erp.integrations.odoo.purchase import validate_draft_purchase_arguments
from agent_erp.mcp.server import build_mcp_server
from agent_erp.security.approval_context import (
    issue_approval_token,
    validate_approval_token,
)

TEST_SIGNING_KEY = "test-signing-key-32-characters-long"


def purchase_arguments():
    return {
        "vendor_id": 10,
        "company_id": 1,
        "currency_id": 2,
        "lines": [
            {
                "product_id": 20,
                "uom_id": 3,
                "quantity": 5,
                "unit_price": "12.50",
            }
        ],
    }


class Phase2ApprovalTests(unittest.TestCase):
    def test_approval_token_accepts_exact_normalized_arguments(self):
        raw = purchase_arguments()
        normalized = validate_draft_purchase_arguments(raw)
        token = issue_approval_token(
            TEST_SIGNING_KEY,
            execution_id="exec-1",
            requesting_user_id="user-1",
            mapped_odoo_identity="odoo-user-1",
            approval_id="approval-1",
            arguments=normalized,
        )

        context = validate_approval_token(
            TEST_SIGNING_KEY,
            token,
            normalized,
        )

        self.assertEqual(context.execution_id, "exec-1")
        self.assertEqual(context.approval_status, "APPROVED")

    def test_argument_tampering_rejects_approval(self):
        normalized = validate_draft_purchase_arguments(purchase_arguments())
        token = issue_approval_token(
            TEST_SIGNING_KEY,
            execution_id="exec-1",
            requesting_user_id="user-1",
            mapped_odoo_identity="odoo-user-1",
            approval_id="approval-1",
            arguments=normalized,
        )
        changed = dict(normalized)
        changed["vendor_id"] = 99

        with self.assertRaisesRegex(PermissionError, "arguments have changed"):
            validate_approval_token(TEST_SIGNING_KEY, token, changed)

    def test_expired_approval_is_rejected(self):
        normalized = validate_draft_purchase_arguments(purchase_arguments())
        token = issue_approval_token(
            TEST_SIGNING_KEY,
            execution_id="exec-1",
            requesting_user_id="user-1",
            mapped_odoo_identity="odoo-user-1",
            approval_id="approval-1",
            arguments=normalized,
            expiry=datetime.now(UTC) - timedelta(minutes=1),
        )

        with self.assertRaisesRegex(PermissionError, "expired"):
            validate_approval_token(TEST_SIGNING_KEY, token, normalized)


class Phase2MCPTests(unittest.TestCase):
    def test_server_lists_only_registered_write_tool(self):
        from agent_erp.tools.registry import TOOL_REGISTRY

        client_odoo = Mock()
        server = build_mcp_server(client_odoo, TEST_SIGNING_KEY)

        async def run():
            async with Client(server) as client:
                result = await client.list_tools()
                return [tool.name for tool in result.tools]

        names = asyncio.run(run())
        self.assertIn("create_draft_purchase_order", names)
        self.assertEqual(set(names), set(TOOL_REGISTRY))

        narrow = build_mcp_server(client_odoo, TEST_SIGNING_KEY, include_all_tools=False)

        async def run_narrow():
            async with Client(narrow) as client:
                result = await client.list_tools()
                return [tool.name for tool in result.tools]

        self.assertEqual(asyncio.run(run_narrow()), ["create_draft_purchase_order"])

    def test_invalid_approval_returns_rejection_and_no_odoo_call(self):
        client_odoo = Mock()
        server = build_mcp_server(client_odoo, TEST_SIGNING_KEY)
        arguments = purchase_arguments()

        async def run():
            async with Client(server) as client:
                return await client.call_tool(
                    "create_draft_purchase_order",
                    {
                        "approval_token": "invalid-token",
                        **arguments,
                    },
                )

        result = asyncio.run(run())
        self.assertTrue(result.is_error)
        client_odoo.call.assert_not_called()

    def test_valid_approval_creates_one_draft_order(self):
        normalized = validate_draft_purchase_arguments(purchase_arguments())
        token = issue_approval_token(
            TEST_SIGNING_KEY,
            execution_id="exec-1",
            requesting_user_id="user-1",
            mapped_odoo_identity="odoo-user-1",
            approval_id="approval-1",
            arguments=normalized,
        )
        client_odoo = Mock()
        client_odoo.call.side_effect = [
            [],
            [77],
            [
                {
                    "id": 77,
                    "name": "P00077",
                    "state": "draft",
                    "order_line": [100],
                }
            ],
        ]
        server = build_mcp_server(client_odoo, TEST_SIGNING_KEY)

        async def run():
            async with Client(server) as client:
                return await client.call_tool(
                    "create_draft_purchase_order",
                    {
                        "approval_token": token,
                        **purchase_arguments(),
                    },
                )

        result = asyncio.run(run())
        self.assertFalse(result.is_error)
        self.assertEqual(client_odoo.call.call_count, 3)

    def test_repeat_approval_returns_existing_order_without_second_create(self):
        normalized = validate_draft_purchase_arguments(purchase_arguments())
        token = issue_approval_token(
            TEST_SIGNING_KEY,
            execution_id="exec-1",
            requesting_user_id="user-1",
            mapped_odoo_identity="odoo-user-1",
            approval_id="approval-1",
            arguments=normalized,
        )
        client_odoo = Mock()
        client_odoo.call.return_value = [
            {
                "id": 77,
                "name": "P00077",
                "state": "draft",
                "order_line": [100],
            }
        ]
        server = build_mcp_server(client_odoo, TEST_SIGNING_KEY)

        async def run():
            async with Client(server) as client:
                return await client.call_tool(
                    "create_draft_purchase_order",
                    {
                        "approval_token": token,
                        **purchase_arguments(),
                    },
                )

        result = asyncio.run(run())
        self.assertFalse(result.is_error)
        self.assertEqual(client_odoo.call.call_count, 1)


if __name__ == "__main__":
    unittest.main()
