"""Unit tests for all explicit Odoo 20 app read/write tools and the unified executor."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from agent_erp.integrations.odoo.apps import (
    calendar,
    contacts,
    expenses,
    hr,
    inventory,
    invoicing,
    manufacturing,
    projects,
    recruitment,
    sales,
)
from agent_erp.integrations.odoo.client import OdooAPIError
from agent_erp.security.approval_context import issue_approval_token
from agent_erp.tools.executor import WRITE_HANDLERS, execute_tool
from agent_erp.tools.registry import TOOL_REGISTRY, list_domains

TEST_KEY = "unit-test-signing-key-32-bytes-long"


class AllOdooAppToolTests(unittest.TestCase):
    def test_all_expected_domains_registered_with_reads_and_writes(self):
        expected = {
            "calendar",
            "contacts",
            "expenses",
            "hr",
            "inventory",
            "invoicing",
            "manufacturing",
            "projects",
            "purchasing",
            "recruitment",
            "sales",
        }
        self.assertEqual(set(list_domains()), expected)
        for domain in expected:
            domain_tools = [c for c in TOOL_REGISTRY.values() if c.erp_domain == domain]
            self.assertTrue(any(c.risk_level == "read" for c in domain_tools), f"{domain} missing read tools")
            self.assertTrue(any(c.risk_level == "write" for c in domain_tools), f"{domain} missing write tools")

    def test_every_write_tool_in_registry_has_handler(self):
        for name, contract in TOOL_REGISTRY.items():
            if contract.risk_level == "write" and name != "create_draft_purchase_order":
                self.assertIn(name, WRITE_HANDLERS)

    def test_contacts_read_and_create(self):
        client = Mock()
        client.call.side_effect = [
            [{"id": 1, "name": "Acme"}],
            [11],
            [{"id": 11, "name": "Beta Corp", "is_company": True}],
        ]
        found = contacts.search_contacts(client, query="Acme")
        self.assertEqual(len(found["contacts"]), 1)
        created = contacts.create_contact(client, name="Beta Corp", is_company=True, email="hi@beta.example")
        self.assertEqual(created["status"], "created")
        self.assertEqual(created["contact"]["id"], 11)

    def test_sales_draft_only_and_update_guard(self):
        client = Mock()
        client.call.side_effect = [[12], [{"id": 12, "state": "draft"}]]
        res = sales.create_draft_sales_order(client, partner_id=1, lines=[{"product_id": 2, "quantity": 3}])
        self.assertEqual(res["order"]["state"], "draft")

        confirmed_client = Mock()
        confirmed_client.call.return_value = [{"id": 12, "state": "sale"}]
        with self.assertRaisesRegex(OdooAPIError, "only"):
            sales.update_draft_sales_order(confirmed_client, order_id=12, note="nope")

    def test_invoicing_draft_move_and_payment(self):
        client = Mock()
        client.call.side_effect = [
            [20],
            [{"id": 20, "state": "draft", "move_type": "out_invoice"}],
            [21],
            [{"id": 21, "state": "draft", "payment_type": "inbound"}],
        ]
        inv = invoicing.create_draft_customer_invoice(
            client,
            partner_id=1,
            lines=[{"name": "Consulting", "quantity": 2, "price_unit": 100}],
        )
        self.assertEqual(inv["move"]["state"], "draft")
        pay = invoicing.create_draft_payment(
            client,
            partner_id=1,
            amount=200,
            payment_type="inbound",
            partner_type="customer",
            journal_id=5,
            memo="INV-20",
        )
        self.assertEqual(pay["payment"]["state"], "draft")

    def test_inventory_product_and_draft_transfer(self):
        client = Mock()
        client.call.side_effect = [
            [30],
            [{"id": 30, "name": "Bolt", "type": "consu"}],
            [31],
            [{"id": 31, "state": "draft"}],
        ]
        prod = inventory.create_product(client, name="Bolt", product_type="consu", list_price=1.5)
        self.assertEqual(prod["product"]["id"], 30)
        tr = inventory.create_draft_inventory_transfer(
            client,
            picking_type_id=1,
            location_id=2,
            location_dest_id=3,
            moves=[{"product_id": 30, "quantity": 5, "uom_id": 1}],
        )
        self.assertEqual(tr["transfer"]["state"], "draft")

    def test_manufacturing_draft_mo(self):
        client = Mock()
        client.call.side_effect = [[40], [{"id": 40, "state": "draft"}]]
        mo = manufacturing.create_draft_manufacturing_order(client, product_id=2, product_qty=4, uom_id=1)
        self.assertEqual(mo["order"]["state"], "draft")

    def test_projects_expenses_recruitment_hr_calendar(self):
        client = Mock()
        client.call.side_effect = [
            [50],
            [{"id": 50, "name": "Launch"}],
            [51],
            [{"id": 51, "state": "draft"}],
            [52],
            [{"id": 52, "partner_name": "Jane Doe"}],
            [53],
            [{"id": 53, "name": "Alice"}],
            [54],
            [{"id": 54, "name": "Standup"}],
        ]
        self.assertEqual(projects.create_project(client, name="Launch")["status"], "created")
        self.assertEqual(
            expenses.create_draft_expense(client, name="Train", employee_id=1, currency_id=1, total_amount_currency=25)[
                "expense"
            ]["state"],
            "draft",
        )
        self.assertEqual(recruitment.create_applicant(client, partner_name="Jane Doe")["status"], "created")
        self.assertEqual(hr.create_employee(client, name="Alice")["status"], "created")
        self.assertEqual(
            calendar.create_calendar_event(
                client,
                name="Standup",
                start="2026-12-30 09:00:00",
                stop="2026-12-30 09:30:00",
            )["status"],
            "created",
        )

    def test_executor_blocks_unapproved_write_and_allows_approved_write(self):
        client = Mock()
        args = {"name": "New Contact", "is_company": True}
        with self.assertRaises(PermissionError):
            execute_tool(client, "create_contact", args, signing_key=TEST_KEY, approval_token=None)
        client.call.assert_not_called()

        token = issue_approval_token(
            TEST_KEY,
            execution_id="exec-c1",
            requesting_user_id="user-1",
            mapped_odoo_identity="odoo-1",
            approval_id="appr-1",
            arguments=args,
            tool_name="create_contact",
            tool_version="1.0.0",
        )
        client.call.side_effect = [[99], [{"id": 99, "name": "New Contact", "is_company": True}]]
        result = execute_tool(
            client,
            "create_contact",
            args,
            signing_key=TEST_KEY,
            approval_token=token,
        )
        self.assertEqual(result["status"], "created")

    def test_executor_rejects_token_for_wrong_tool(self):
        client = Mock()
        args = {"name": "New Contact"}
        token = issue_approval_token(
            TEST_KEY,
            execution_id="exec-c2",
            requesting_user_id="user-1",
            mapped_odoo_identity="odoo-1",
            approval_id="appr-2",
            arguments=args,
            tool_name="create_project",
            tool_version="1.0.0",
        )
        with self.assertRaisesRegex(PermissionError, "not valid for this tool"):
            execute_tool(client, "create_contact", args, signing_key=TEST_KEY, approval_token=token)
        client.call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
