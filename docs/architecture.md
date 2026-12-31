# AgentERP Architecture & Design Reference

This document holds detailed design notes moved out of `README.md`.

## Status

Single-user MVP, not for shared use. The CLI + MCP mode is the active path.
The FastAPI service (`src/agent_erp/api/`) is **experimental and unsupported**.

## Execution Flow

1. **CLI (`src/agent_erp/cli/cli.py`, `src/agent_erp/cli/ui.py`)** accepts a user message,
   loads conversation history from PostgreSQL, and invokes `ConversationalAgent`.
2. **Agent (`src/agent_erp/agent/assistant.py`)** discovers tools dynamically via
   `MCPConnectionManager` (`list_tools()`), filters relevant tools for the turn, and runs
   up to 5 read steps with compacted observations.
   - There is no `_classify_turn_mode` turn gate: natural edits like `"rename contact 5 to Bob"`
     and follow-up replies that only supply a missing argument work directly.
   - Every write tool still stops at policy checks and a durable human approval interrupt.
   - Unknown arguments and out-of-bounds integer adjustments are reported to the user.
   - On `update_*` tools, optional text fields accept `""` to clear the value in Odoo
     (displayed on the approval card as `old -> (empty)`).
3. **Approval Card & Preconditions (`src/agent_erp/agent/provenance.py`, `preconditions.py`, `cli/ui.py`)**:
   - Record IDs are resolved by `(record_type, id)`, never ID alone; `order_id` follows the
     target tool (`sale_order` vs `manufacturing_order`), and unknown types display only the ID.
   - Purchase/sales/transfer line items (`lines`, `moves`) resolve and display product names.
   - Each write argument is labeled in code with its source: `"user message"`,
     `"tool result (<tool> #<id>)"`, `"earlier conversation"`, or `"not found"`.
   - Regex matches in retrieved ERP records produce warnings on the card, never silent blocks.
   - `update_*` tools snapshot current values before approval and void the approval if any
     tracked field changed (or if a draft-only record left `draft` state).
   - `create_draft_purchase_order` snapshots vendor **list prices** (`vendor_list_prices`) and
     `expected_min_qty` (when `list_low_stock_products` observed the item) so rechecks compare
     list price to list price rather than the user's negotiated offer price.
4. **Durable LangGraph StateGraph (`src/agent_erp/agent/graph.py`, `checkpoints.py`, `approval_helpers.py`)**:
   - Approval waits persist via `SQLAlchemyCheckpointSaver` (`agent_checkpoints`,
     `agent_checkpoint_writes`).
   - Approval tokens (HS256 JWTs signed with `AGENTERP_MCP_SIGNING_KEY`) are passed in memory
     during resume and scrubbed from checkpoint payloads before serialization.
   - Both `assistant.py` and `bridge.py` share `approval_helpers.py` for creating, deciding,
     and finalizing durable approval/operation rows.
5. **MCP Server (`src/agent_erp/mcp/server.py`, `client.py`, `manager.py`)**:
   - Binds only to loopback hosts (`127.0.0.1`, `::1`, `localhost`).
   - Refuses to start without both `AGENTERP_MCP_SIGNING_KEY` and `AGENTERP_MCP_AUTH_SECRET`.
   - Requires `Authorization: Bearer <AGENTERP_MCP_AUTH_SECRET>` on every HTTP request (reads and writes).
   - Validates each write's HS256 `approval_token` against exact canonical arguments, tool name/version,
     expiry, and operation key.
   - Records `operation_key` durably in `mcp_used_tokens` (`PRIMARY KEY`) **before** calling Odoo,
     rejecting concurrent or post-restart token reuse.
   - Returns structured JSON error metadata (`error_type`, `outcome`, `message`) via `ToolError` so
     `OdooTimeoutError`, `OdooUnknownOutcomeError`, `OdooVerificationError`, and dropped connections
     after a write was sent surface as `UNKNOWN` (never auto-retried).
6. **Odoo 20 Integration (`src/agent_erp/integrations/odoo/`)**:
   - 67 explicit tools across 11 domains (39 read + 28 safe/draft-only write).
   - Optional addon `odoo_addons/agent_erp_idempotency/` adds `x_agent_erp_operation_key`
     and `x_agent_erp_action_hash` with an Odoo 20 `models.Constraint` uniqueness constraint.

## Registered Tools (67 total: 39 read, 28 write)

| Domain | Read Tools (39) | Write Tools — Approval Required (28) |
|---|---|---|
| `calendar` | `search_calendar_events`, `get_calendar_event` | `create_calendar_event`, `update_calendar_event` |
| `contacts` | `search_contacts`, `get_contact` | `create_contact`, `update_contact` |
| `expenses` | `search_expenses`, `get_expense` | `create_draft_expense`, `update_draft_expense` |
| `hr` | `search_users`, `search_employees`, `get_employee`, `list_departments`, `search_attendance` | `create_employee`, `update_employee`, `create_department`, `create_attendance_entry` |
| `inventory` | `search_products`, `get_product`, `get_product_template`, `search_stock_quants`, `search_inventory_transfers`, `list_warehouses_and_locations` | `create_product`, `update_product`, `create_draft_inventory_transfer` |
| `invoicing` | `search_customer_invoices`, `search_vendor_bills`, `get_invoice_or_bill`, `search_payments`, `list_journals` | `create_draft_customer_invoice`, `create_draft_vendor_bill`, `create_draft_payment` |
| `manufacturing` | `search_manufacturing_orders`, `get_manufacturing_order`, `search_bills_of_material` | `create_draft_manufacturing_order`, `update_draft_manufacturing_order` |
| `projects` | `search_projects`, `search_project_tasks`, `get_project_task` | `create_project`, `create_project_task`, `update_project_task` |
| `purchasing` | `list_low_stock_products`, `get_vendor_options`, `search_purchase_orders`, `list_open_purchase_lines`, `get_purchase_order` | `create_draft_purchase_order` |
| `recruitment` | `search_open_positions`, `get_job_position`, `search_applicants`, `get_applicant` | `create_job_position`, `update_job_position`, `create_applicant`, `update_applicant` |
| `sales` | `search_sales_orders`, `get_sales_order` | `create_draft_sales_order`, `update_draft_sales_order` |

## Alembic Migrations

- `20261229_001`: core durable tables (`users`, `odoo_credentials`, `executions`, `execution_events`, `jobs`, `tool_invocations`, `approval_requests`, `approval_decisions`, `operations`, `audit_logs`)
- `20261229_002`: LangGraph checkpoints (`agent_checkpoints`, `agent_checkpoint_writes`)
- `20261229_003`: persistent conversations (`conversations`, `conversation_messages`)
- `20261231_004`: durable single-use MCP token ledger (`mcp_used_tokens`)

## Verified Odoo 20 Schema Notes

- `purchase.order.line` uses `uom_id` (not `product_uom`); `purchase.order` uses `picking_type_id`.
- `sale.order.line` uses `product_uom_id`.
- `account.payment` uses `memo`.
- `hr.expense.sheet` is removed; expenses live on `hr.expense`.
- `hr.applicant` uses `partner_name` (no `name` or `user_id`).
- `res.partner` has no `mobile` or `company_type`.
