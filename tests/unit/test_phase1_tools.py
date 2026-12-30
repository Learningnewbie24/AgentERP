import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock

from agent_erp.cli import cli
from agent_erp.integrations.odoo.client import OdooAPIError
from agent_erp.integrations.odoo.tools import (
    get_purchase_order,
    get_vendor_options,
    list_low_stock_products,
    list_open_purchase_lines,
)
from agent_erp.tools.registry import TOOL_REGISTRY


def catalog_with(*model_names):
    models = {}
    for model_name in model_names:
        fields = {
            "product.product": [
                "name",
                "default_code",
                "qty_available",
                "incoming_qty",
                "outgoing_qty",
                "virtual_available",
                "reordering_min_qty",
                "reordering_max_qty",
                "uom_id",
                "active",
            ],
            "product.supplierinfo": [
                "partner_id",
                "price",
                "currency_id",
                "min_qty",
                "delay",
                "product_id",
                "product_tmpl_id",
                "uom_id",
            ],
            "purchase.order.line": [
                "order_id",
                "product_id",
                "product_qty",
                "qty_received",
                "qty_invoiced",
                "price_unit",
                "product_uom",
                "name",
                "state",
            ],
            "purchase.order": [
                "name",
                "partner_id",
                "partner_ref",
                "state",
                "date_order",
                "date_planned",
                "amount_total",
                "currency_id",
                "company_id",
                "order_line",
            ],
            "stock.warehouse.orderpoint": [
                "active",
                "product_id",
                "product_min_qty",
                "product_max_qty",
                "qty_forecast",
                "warehouse_id",
                "location_id",
            ],
        }[model_name]
        models[model_name] = {
            "model": model_name,
            "fields": [
                {
                    "name": field_name,
                    "ttype": "char",
                    "readonly": False,
                }
                for field_name in fields
            ],
        }
    return {"models": models}


class Phase1ReadToolTests(unittest.TestCase):
    def test_registry_contains_only_phase1_read_tools(self):
        purchasing_reads = {
            name: contract
            for name, contract in TOOL_REGISTRY.items()
            if contract.erp_domain == "purchasing" and contract.classification == "read"
        }
        self.assertEqual(
            set(purchasing_reads),
            {
                "list_low_stock_products",
                "get_vendor_options",
                "search_purchase_orders",
                "list_open_purchase_lines",
                "get_purchase_order",
            },
        )
        self.assertTrue(all(contract.risk_level in {"read", "write"} for contract in TOOL_REGISTRY.values()))
        self.assertGreaterEqual(len(TOOL_REGISTRY), 50)

    def test_low_stock_uses_forecast_quantity_and_deterministic_filter(self):
        catalog = catalog_with("product.product", "stock.warehouse.orderpoint")
        client = Mock()
        client.call.side_effect = [
            [
                {
                    "id": 5,
                    "product_id": [42, "Bolt"],
                    "product_min_qty": 8.0,
                    "product_max_qty": 20.0,
                    "qty_forecast": 7.0,
                    "warehouse_id": [1, "Main Warehouse"],
                    "location_id": [8, "Stock"],
                }
            ],
            [
                {
                    "id": 42,
                    "name": "Bolt",
                    "default_code": "BOLT",
                    "qty_available": 10.0,
                    "incoming_qty": 2.0,
                    "outgoing_qty": 15.0,
                    "virtual_available": 7.0,
                    "reordering_min_qty": 8.0,
                    "reordering_max_qty": 20.0,
                    "uom_id": [1, "Units"],
                }
            ],
        ]

        result = list_low_stock_products(client, catalog, limit=10)

        self.assertEqual(result["quantity_basis"], "forecast_qty")
        self.assertEqual(result["products"][0]["id"], 42)
        self.assertEqual(client.call.call_count, 2)
        payload = client.call.call_args_list[0].args[2]
        self.assertIn(["active", "=", True], payload["domain"])
        self.assertEqual(payload["limit"], 10)

    def test_vendor_options_returns_verified_supplier_records(self):
        catalog = catalog_with("product.supplierinfo")
        client = Mock()
        client.call.return_value = [
            {
                "id": 7,
                "partner_id": [3, "Example Vendor"],
                "price": 12.5,
                "min_qty": 5.0,
                "delay": 3,
            }
        ]

        result = get_vendor_options(client, catalog, product_id=42)

        self.assertEqual(result["product_id"], 42)
        self.assertEqual(result["vendors"][0]["price"], 12.5)
        domain = client.call.call_args.args[2]["domain"]
        self.assertIn(["product_id", "=", 42], domain)

    def test_purchase_tools_report_missing_purchase_app_as_unavailable(self):
        catalog = {"models": {}}
        client = Mock()

        with self.assertRaisesRegex(OdooAPIError, "purchase.order.line is unavailable"):
            list_open_purchase_lines(client, catalog)
        with self.assertRaisesRegex(OdooAPIError, "purchase.order is unavailable"):
            get_purchase_order(client, catalog, 42)

        client.call.assert_not_called()

    def test_open_purchase_lines_filter_received_quantity(self):
        catalog = catalog_with("purchase.order.line")
        client = Mock()
        client.call.return_value = [
            {"id": 1, "product_qty": 10.0, "qty_received": 2.0, "state": "purchase"},
            {"id": 2, "product_qty": 10.0, "qty_received": 10.0, "state": "purchase"},
            {"id": 3, "product_qty": 10.0, "qty_received": 0.0, "state": "cancel"},
        ]

        result = list_open_purchase_lines(client, catalog, product_id=42)

        self.assertEqual([line["id"] for line in result["lines"]], [1])

    def test_tools_cli_lists_registry_without_odoo_credentials(self):
        output = StringIO()
        with redirect_stdout(output):
            exit_code = cli.main(["tools", "list"])

        self.assertEqual(exit_code, 0)
        rendered = output.getvalue()
        self.assertIn("list_low_stock_products", rendered)
        self.assertIn("get_vendor_options", rendered)
        self.assertIn("list_open_purchase_lines", rendered)
        self.assertIn("get_purchase_order", rendered)

    def test_tools_cli_inspect_returns_serializable_contract(self):
        output = StringIO()
        with redirect_stdout(output):
            exit_code = cli.main(["tools", "inspect", "list_low_stock_products"])

        self.assertEqual(exit_code, 0)
        contract = json.loads(output.getvalue())
        self.assertEqual(contract["name"], "list_low_stock_products")
        self.assertEqual(contract["classification"], "read")


if __name__ == "__main__":
    unittest.main()
