"""End-to-end tests for error classification, retries, search options, response format, and multi-step workflows."""

from __future__ import annotations

import http.client
import io
import json
import unittest
import urllib.error
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agent_erp.agent.assistant import ConversationalAgent
from agent_erp.agent.planner import build_task_context
from agent_erp.database.models import Base, User
from agent_erp.errors import RetryPolicy, classify_error, run_with_retry
from agent_erp.integrations.odoo.apps import contacts, invoicing, sales
from agent_erp.integrations.odoo.client import (
    OdooAPIError,
    OdooAuthenticationError,
    OdooClient,
    OdooRateLimitError,
    OdooTimeoutError,
    OdooTransportError,
    OdooUnknownOutcomeError,
    OdooVerificationError,
)
from agent_erp.mcp.adapter import filter_relevant_tools
from agent_erp.mcp.manager import DiscoveredTool, MCPConnection, MCPConnectionManager
from agent_erp.mcp.server import build_mcp_server
from agent_erp.tools.executor import execute_tool
from agent_erp.tools.registry import TOOL_REGISTRY
from agent_erp.tools.responses import standardize_error_response, standardize_tool_response

TEST_KEY = "workflow-errors-test-key-32bytes"


class FakeLLM:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.prompts: list[object] = []

    def invoke(self, messages: object):
        self.prompts.append(messages)
        return SimpleNamespace(content=self.responses.pop(0))


def _http_error(code: int, body: str = '{"message":"err"}') -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="http://127.0.0.1:8069/json/2/res.partner/search_read",
        code=code,
        msg=f"HTTP {code}",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(body.encode("utf-8")),
    )


class ErrorClassificationAndRetryTests(unittest.TestCase):
    def test_classify_error_covers_categories_and_write_safety(self):
        cases = [
            (_http_error(401), False, "AUTH", False, "FAILED"),
            (_http_error(403), False, "PERMISSION", False, "FAILED"),
            (_http_error(404), False, "NOT_FOUND", False, "FAILED"),
            (_http_error(400), False, "VALIDATION", False, "FAILED"),
            (_http_error(409), False, "CONFLICT", False, "FAILED"),
            (_http_error(429), False, "RATE_LIMIT", True, "FAILED"),
            (_http_error(429), True, "RATE_LIMIT", False, "FAILED"),
            (_http_error(504), False, "TIMEOUT", True, "FAILED"),
            (_http_error(504), True, "TIMEOUT", False, "UNKNOWN"),
            (_http_error(503), False, "TRANSPORT", True, "FAILED"),
            (_http_error(503), True, "TRANSPORT", False, "UNKNOWN"),
            (OdooVerificationError("mismatch"), True, "UNKNOWN_OUTCOME", False, "UNKNOWN"),
            (OdooUnknownOutcomeError("dropped"), True, "UNKNOWN_OUTCOME", False, "UNKNOWN"),
            (ConnectionRefusedError("refused"), True, "TRANSPORT", False, "FAILED"),
            (PermissionError("bad token"), True, "PERMISSION", False, "FAILED"),
        ]
        for err, is_write, expected_cat, expected_retry, expected_outcome in cases:
            with self.subTest(err=type(err).__name__, is_write=is_write, code=getattr(err, "code", None)):
                info = classify_error(err, is_write=is_write)
                self.assertEqual(info.category, expected_cat)
                self.assertIs(info.retryable, expected_retry)
                self.assertEqual(info.outcome, expected_outcome)

    def test_run_with_retry_retries_transient_reads_only(self):
        sleeps: list[float] = []
        policy = RetryPolicy(max_attempts=3, base_delay_seconds=0.1, max_delay_seconds=0.5, jitter_seconds=0.0)
        attempts = 0

        def flaky_read():
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise OdooRateLimitError("429")
            return {"ok": True}

        res = run_with_retry(flaky_read, is_write=False, policy=policy, sleep_fn=sleeps.append)
        self.assertEqual(res, {"ok": True})
        self.assertEqual(attempts, 3)
        self.assertEqual(sleeps, [0.1, 0.2])

        # Non-retryable read error fails on attempt 1
        auth_attempts = 0

        def bad_auth():
            nonlocal auth_attempts
            auth_attempts += 1
            raise OdooAuthenticationError("401")

        with self.assertRaises(OdooAuthenticationError):
            run_with_retry(bad_auth, is_write=False, policy=policy, sleep_fn=sleeps.append)
        self.assertEqual(auth_attempts, 1)

        # Write NEVER retries even on transient errors
        write_attempts = 0

        def flaky_write():
            nonlocal write_attempts
            write_attempts += 1
            raise OdooTimeoutError("timeout")

        with self.assertRaises(OdooTimeoutError):
            run_with_retry(flaky_write, is_write=True, policy=policy, sleep_fn=sleeps.append)
        self.assertEqual(write_attempts, 1)

    def test_odoo_client_retries_429_read_and_never_retries_write(self):
        policy = RetryPolicy(max_attempts=3, base_delay_seconds=0.0, max_delay_seconds=0.0, jitter_seconds=0.0)
        client = OdooClient("http://127.0.0.1:8069", "key", "db", retry_policy=policy)

        ok_resp = Mock()
        ok_resp.__enter__ = Mock(return_value=ok_resp)
        ok_resp.__exit__ = Mock(return_value=False)
        ok_resp.read.return_value = b'[{"id": 1}]'

        with patch("urllib.request.urlopen", side_effect=[_http_error(429), ok_resp]) as mock_open:
            rows = client.call("res.partner", "search_read", {"domain": [], "fields": ["id"]})
            self.assertEqual(rows, [{"id": 1}])
            self.assertEqual(mock_open.call_count, 2)

        with patch("urllib.request.urlopen", side_effect=_http_error(401)) as mock_open:
            with self.assertRaises(OdooAuthenticationError):
                client.call("res.partner", "search_read", {"domain": [], "fields": ["id"]})
            self.assertEqual(mock_open.call_count, 1)

        with patch("urllib.request.urlopen", side_effect=http.client.RemoteDisconnected("bye")) as mock_open:
            with self.assertRaises(OdooUnknownOutcomeError):
                client.call("res.partner", "create", {"vals_list": [{"name": "NoRetry"}]})
            self.assertEqual(mock_open.call_count, 1)


class SearchAndResponseFormatTests(unittest.TestCase):
    def test_search_supports_pagination_sorting_dates_filters_and_field_selection(self):
        client = Mock()
        client.call.return_value = [{"id": 10, "name": "SO10"}, {"id": 11, "name": "SO11"}]

        res = sales.search_sales_orders(
            client,
            query="SO",
            state="draft",
            date_from="2027-01-01",
            date_to="2027-01-31",
            limit=2,
            offset=4,
            order="amount_total desc, id asc",
            fields=["name", "amount_total"],
            filters=[{"field": "amount_total", "op": ">=", "value": 100}],
        )
        self.assertEqual(res["meta"]["offset"], 4)
        self.assertEqual(res["meta"]["limit"], 2)
        self.assertTrue(res["meta"]["has_more"])
        self.assertEqual(res["meta"]["order"], "amount_total desc, id asc")
        self.assertIn("id", res["meta"]["fields"])  # id always preserved

        payload = client.call.call_args.args[2]
        self.assertEqual(payload["offset"], 4)
        self.assertEqual(payload["limit"], 2)
        self.assertEqual(payload["order"], "amount_total desc, id asc")
        self.assertEqual(payload["fields"], ["id", "name", "amount_total"])
        self.assertIn(["name", "ilike", "SO"], payload["domain"])
        self.assertIn(["date_order", ">=", "2027-01-01"], payload["domain"])
        self.assertIn(["date_order", "<=", "2027-01-31"], payload["domain"])
        self.assertIn(["amount_total", ">=", 100], payload["domain"])

    def test_search_rejects_disallowed_fields_operators_and_sort_clauses(self):
        client = Mock()
        with self.assertRaisesRegex(OdooAPIError, "not sortable"):
            contacts.search_contacts(client, order="password desc")
        with self.assertRaisesRegex(OdooAPIError, "Unsupported field"):
            contacts.search_contacts(client, fields=["name", "secret_field"])
        with self.assertRaisesRegex(OdooAPIError, "not allowed"):
            invoicing.search_customer_invoices(client, filters=[{"field": "state", "op": "child_of", "value": "draft"}])
        with self.assertRaisesRegex(OdooAPIError, "requires a list"):
            invoicing.search_customer_invoices(client, filters=[{"field": "state", "op": "in", "value": "draft"}])
        with self.assertRaisesRegex(OdooAPIError, "limit"):
            contacts.search_contacts(client, limit=99)

    def test_standardized_tool_response_and_error_envelopes(self):
        client = Mock()
        client.call.return_value = [{"id": 1, "name": "Acme"}]
        res = execute_tool(client, "search_contacts", {"query": "Acme", "limit": 5, "offset": 0})
        self.assertIs(res["ok"], True)
        self.assertEqual(res["tool"], "search_contacts")
        self.assertEqual(res["contacts"], [{"id": 1, "name": "Acme"}])
        self.assertEqual(res["meta"]["count"], 1)
        self.assertEqual(res["meta"]["limit"], 5)
        self.assertIs(res["meta"]["has_more"], False)

        # Error envelope preserves structured metadata
        err = standardize_error_response("search_contacts", classify_error(OdooTransportError("down")))
        self.assertIs(err["ok"], False)
        self.assertEqual(err["error"]["code"], "TRANSPORT_ERROR")
        self.assertIs(err["error"]["retryable"], True)

        # Write response also includes ok + meta
        write_env = standardize_tool_response("create_contact", {"status": "created", "contact": {"id": 9}})
        self.assertIs(write_env["ok"], True)
        self.assertEqual(write_env["meta"]["status"], "created")


class PlanningAndEndToEndWorkflowTests(unittest.TestCase):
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

    def test_planner_builds_multi_step_plans_and_boosts_hinted_tools(self):
        repl = build_task_context("check low stock items and get vendor options to draft a purchase order")
        self.assertEqual(repl.intent, "replenishment_workflow")
        self.assertEqual(
            [s.tool_hint for s in repl.steps],
            ["list_low_stock_products", "get_vendor_options", "create_draft_purchase_order"],
        )

        upd = build_task_context("find contact Acme and update its phone number")
        self.assertEqual(upd.intent, "lookup_and_update")
        self.assertEqual([s.tool_hint for s in upd.steps], ["search_contacts", "update_contact"])

        emp = build_task_context("check user 1 profile and create an employee record")
        self.assertEqual(emp.intent, "user_to_employee")
        self.assertEqual([s.tool_hint for s in emp.steps], ["search_users", "create_employee"])

        inv_pay = build_task_context("summarize customer invoices and recent payments")
        self.assertEqual(inv_pay.intent, "multi_step_read")
        self.assertEqual([s.tool_hint for s in inv_pay.steps], ["search_customer_invoices", "search_payments"])

        # Tool descriptions reflect search enhancements
        self.assertIn("pagination", TOOL_REGISTRY["search_contacts"].description.lower())
        self.assertIn("date ranges", TOOL_REGISTRY["search_sales_orders"].description.lower())

        # filter_relevant_tools always keeps hinted workflow tools
        discovered = [
            DiscoveredTool(
                name=c.name,
                description=f"[{c.erp_domain}] {c.description}",
                input_schema=c.input_schema,
                connection_name="odoo",
                is_read_only=(c.risk_level == "read"),
            )
            for c in TOOL_REGISTRY.values()
        ]
        filtered = filter_relevant_tools(
            discovered,
            "do it",
            tool_hints=repl.tool_hints(),
            domains=repl.domains,
            max_tools=6,
        )
        names = [t.name for t in filtered]
        for expected in ("list_low_stock_products", "get_vendor_options", "create_draft_purchase_order"):
            self.assertIn(expected, names)

    def test_e2e_lookup_then_update_workflow_with_approval(self):
        def _odoo_call(model: str, method: str, payload: dict):
            if model == "res.partner" and method == "search_read":
                return [{"id": 5, "name": "Acme Corp", "phone": "555-0100"}]
            if model == "res.partner" and method == "read":
                if payload.get("ids") == [5]:
                    return [{"id": 5, "name": "Acme Corp", "phone": "555-9999"}]
                return [{"id": 5, "name": "Acme Corp", "phone": "555-0100"}]
            if model == "res.partner" and method == "write":
                return True
            return []

        odoo = Mock()
        odoo.call.side_effect = _odoo_call
        llm = FakeLLM(
            [
                json.dumps({"action": "tool", "tool": "search_contacts", "arguments": {"query": "Acme"}}),
                json.dumps(
                    {
                        "action": "tool",
                        "tool": "update_contact",
                        "arguments": {"contact_id": 5, "phone": "555-9999"},
                    }
                ),
            ]
        )
        server = build_mcp_server(odoo, TEST_KEY)
        manager = MCPConnectionManager([MCPConnection(name="odoo", target=server)])
        agent = ConversationalAgent(self.Session, llm=llm, mcp_manager=manager, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")

        pending = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="find contact Acme and update its phone to 555-9999",
        )
        self.assertEqual(pending["status"], "AWAITING_APPROVAL")
        self.assertEqual(pending["evaluation"]["status"], "awaiting_approval")
        self.assertEqual(pending["evaluation"]["completed_steps"], 1)
        self.assertEqual(pending["approval"]["preconditions"]["resolved_names"]["contact_id"], "Acme Corp")

        # Verify task context was injected into the LLM prompt
        first_system = llm.prompts[0][0].content  # type: ignore[index]
        self.assertIn("lookup_and_update", first_system)

        done = agent.resume_write(
            conversation_id=conv.id,
            execution_id=pending["execution_id"],
            approval_id=pending["approval"]["approval_id"],
            decision="APPROVED",
            approver_user_id="cli-approver",
            user_request="find contact Acme and update its phone to 555-9999",
        )
        self.assertEqual(done["status"], "COMPLETED")
        self.assertEqual(done["outcome"], "SUCCEEDED")

    def test_e2e_multi_step_read_workflow_and_completion_evaluation(self):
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
                        "qty_available": 2.0,
                        "virtual_available": 2.0,
                        "free_qty": 2.0,
                        "uom_id": [1, "Units"],
                        "default_code": "BOLT",
                    }
                ]
            if model == "product.supplierinfo":
                return [{"id": 9, "partner_id": [3, "Acme"], "price": 4.5, "min_qty": 5, "delay": 2}]
            return []

        odoo = Mock()
        odoo.call.side_effect = _odoo_call
        llm = FakeLLM(
            [
                json.dumps({"action": "tool", "tool": "list_low_stock_products", "arguments": {}}),
                json.dumps({"action": "tool", "tool": "get_vendor_options", "arguments": {"product_id": 7}}),
                json.dumps(
                    {
                        "action": "reply",
                        "tool": "",
                        "arguments": {},
                        "message": "Bolt (#7) is low; Acme supplies it at 4.50.",
                    }
                ),
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        out = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="check low stock items and show vendor options",
        )
        self.assertEqual(out["status"], "COMPLETED")
        self.assertEqual(out["evaluation"]["status"], "complete")
        self.assertEqual(out["evaluation"]["completed_steps"], 2)
        self.assertEqual(out["evaluation"]["total_steps"], 2)

    def test_e2e_permanent_read_error_is_classified_and_evaluated_blocked(self):
        odoo = Mock()
        odoo.call.side_effect = OdooAuthenticationError("invalid key")
        llm = FakeLLM(
            [
                json.dumps({"action": "tool", "tool": "search_contacts", "arguments": {"query": "Acme"}}),
                json.dumps({"action": "reply", "tool": "", "arguments": {}, "message": "Auth failed."}),
            ]
        )
        agent = ConversationalAgent(self.Session, llm=llm, odoo_client=odoo, signing_key=TEST_KEY)
        conv = agent.conversations.create("cli-user")
        out = agent.handle_turn(
            conversation_id=conv.id,
            user_id="cli-user",
            user_request="search contacts for Acme",
        )
        self.assertEqual(out["evaluation"]["status"], "blocked")
        self.assertEqual(out["observations"][0]["ok"], False)
        self.assertEqual(out["observations"][0]["error"]["code"], "AUTH_FAILED")
        self.assertIs(out["observations"][0]["error"]["retryable"], False)

    def test_mcp_manager_retries_transient_read_and_never_retries_write(self):
        read_odoo = Mock()
        read_odoo.call.side_effect = [OdooRateLimitError("429"), [{"id": 1, "name": "Bolt"}]]
        server = build_mcp_server(read_odoo, TEST_KEY)
        fast_retry = RetryPolicy(max_attempts=3, base_delay_seconds=0.0, max_delay_seconds=0.0, jitter_seconds=0.0)
        manager = MCPConnectionManager([MCPConnection(name="odoo", target=server)], retry_policy=fast_retry)

        res = manager.call_tool("search_products", {"query": "Bolt"})
        self.assertIs(res["ok"], True)
        self.assertEqual(res["products"][0]["name"], "Bolt")
        self.assertEqual(read_odoo.call.call_count, 2)

        from agent_erp.security.approval_context import issue_approval_token

        write_args = {"name": "Once"}
        token = issue_approval_token(
            TEST_KEY,
            execution_id="exec-no-retry",
            requesting_user_id="cli-user",
            mapped_odoo_identity="odoo-user",
            approval_id="appr-no-retry",
            arguments=write_args,
            tool_name="create_contact",
            tool_version="1.0.0",
        )
        write_odoo = Mock()
        write_odoo.call.side_effect = OdooTimeoutError("timed out")
        w_server = build_mcp_server(write_odoo, TEST_KEY)
        w_manager = MCPConnectionManager([MCPConnection(name="odoo", target=w_server)], retry_policy=fast_retry)
        with self.assertRaises(OdooTimeoutError):
            w_manager.call_tool("create_contact", write_args, approval_token=token)
        # Write called Odoo EXACTLY ONCE — zero retries on timeout!
        self.assertEqual(write_odoo.call.call_count, 1)
