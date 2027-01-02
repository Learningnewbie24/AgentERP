"""Trusted dispatcher for all registered AgentERP read and write tools."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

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
from agent_erp.integrations.odoo.client import OdooClient
from agent_erp.integrations.odoo.purchase import create_draft_purchase_order, validate_draft_purchase_arguments
from agent_erp.integrations.odoo.tools import (
    get_purchase_order,
    get_vendor_options,
    list_low_stock_products,
    list_open_purchase_lines,
    search_purchase_orders,
)
from agent_erp.security.approval_context import validate_approval_token

from .registry import TOOL_REGISTRY
from .responses import standardize_tool_response

Handler = Callable[..., dict[str, Any]]


def _build_read_handlers(catalog: dict[str, Any] | None) -> dict[str, Handler]:
    return {
        "list_low_stock_products": lambda client, **kw: list_low_stock_products(client, catalog, **kw),
        "get_vendor_options": lambda client, **kw: get_vendor_options(client, catalog, **kw),
        "search_purchase_orders": search_purchase_orders,
        "list_open_purchase_lines": lambda client, **kw: list_open_purchase_lines(client, catalog, **kw),
        "get_purchase_order": lambda client, **kw: get_purchase_order(client, catalog, **kw),
        "search_contacts": contacts.search_contacts,
        "get_contact": contacts.get_contact,
        "search_sales_orders": sales.search_sales_orders,
        "get_sales_order": sales.get_sales_order,
        "search_customer_invoices": invoicing.search_customer_invoices,
        "search_vendor_bills": invoicing.search_vendor_bills,
        "get_invoice_or_bill": invoicing.get_invoice_or_bill,
        "search_payments": invoicing.search_payments,
        "list_journals": invoicing.list_journals,
        "search_products": inventory.search_products,
        "get_product": inventory.get_product,
        "get_product_template": inventory.get_product_template,
        "search_stock_quants": inventory.search_stock_quants,
        "search_inventory_transfers": inventory.search_inventory_transfers,
        "list_warehouses_and_locations": inventory.list_warehouses_and_locations,
        "search_manufacturing_orders": manufacturing.search_manufacturing_orders,
        "get_manufacturing_order": manufacturing.get_manufacturing_order,
        "search_bills_of_material": manufacturing.search_bills_of_material,
        "search_projects": projects.search_projects,
        "search_project_tasks": projects.search_project_tasks,
        "get_project_task": projects.get_project_task,
        "search_expenses": expenses.search_expenses,
        "get_expense": expenses.get_expense,
        "search_open_positions": recruitment.search_open_positions,
        "get_job_position": recruitment.get_job_position,
        "search_applicants": recruitment.search_applicants,
        "get_applicant": recruitment.get_applicant,
        "search_users": hr.search_users,
        "search_employees": hr.search_employees,
        "get_employee": hr.get_employee,
        "list_departments": hr.list_departments,
        "search_attendance": hr.search_attendance,
        "search_calendar_events": calendar.search_calendar_events,
        "get_calendar_event": calendar.get_calendar_event,
    }


WRITE_HANDLERS: dict[str, Handler] = {
    "create_contact": contacts.create_contact,
    "update_contact": contacts.update_contact,
    "create_draft_sales_order": sales.create_draft_sales_order,
    "update_draft_sales_order": sales.update_draft_sales_order,
    "create_draft_customer_invoice": invoicing.create_draft_customer_invoice,
    "create_draft_vendor_bill": invoicing.create_draft_vendor_bill,
    "create_draft_payment": invoicing.create_draft_payment,
    "create_product": inventory.create_product,
    "update_product": inventory.update_product,
    "create_draft_inventory_transfer": inventory.create_draft_inventory_transfer,
    "create_draft_manufacturing_order": manufacturing.create_draft_manufacturing_order,
    "update_draft_manufacturing_order": manufacturing.update_draft_manufacturing_order,
    "create_project": projects.create_project,
    "create_project_task": projects.create_project_task,
    "update_project_task": projects.update_project_task,
    "create_draft_expense": expenses.create_draft_expense,
    "update_draft_expense": expenses.update_draft_expense,
    "create_job_position": recruitment.create_job_position,
    "update_job_position": recruitment.update_job_position,
    "create_applicant": recruitment.create_applicant,
    "update_applicant": recruitment.update_applicant,
    "create_employee": hr.create_employee,
    "update_employee": hr.update_employee,
    "create_department": hr.create_department,
    "create_attendance_entry": hr.create_attendance_entry,
    "create_calendar_event": calendar.create_calendar_event,
    "update_calendar_event": calendar.update_calendar_event,
}


def execute_tool(
    odoo_client: OdooClient,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    catalog: dict[str, Any] | None = None,
    signing_key: str | None = None,
    approval_token: str | None = None,
) -> dict[str, Any]:
    contract = TOOL_REGISTRY.get(tool_name)
    if contract is None:
        raise ValueError(f"Tool {tool_name!r} is not registered.")

    if contract.risk_level == "read":
        handlers = _build_read_handlers(catalog)
        handler = handlers[tool_name]
        return standardize_tool_response(tool_name, handler(odoo_client, **arguments), arguments=arguments)

    if not signing_key or not approval_token:
        raise PermissionError(f"Write tool {tool_name!r} requires a valid signed approval token.")

    if tool_name == "create_draft_purchase_order":
        normalized = validate_draft_purchase_arguments(arguments)
        context = validate_approval_token(
            signing_key,
            approval_token,
            normalized,
            tool_name=tool_name,
            tool_version=contract.version,
        )
        raw_po = create_draft_purchase_order(
            odoo_client,
            operation_key=context.operation_key,
            arguments=normalized,
        )
        return standardize_tool_response(tool_name, raw_po, arguments=normalized)

    validate_approval_token(
        signing_key,
        approval_token,
        arguments,
        tool_name=tool_name,
        tool_version=contract.version,
    )
    handler = WRITE_HANDLERS[tool_name]
    return standardize_tool_response(tool_name, handler(odoo_client, **arguments), arguments=arguments)
