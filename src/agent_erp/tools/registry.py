"""Explicit, versioned registry metadata for all reviewed AgentERP Odoo tools."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class ToolContract:
    name: str
    version: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    erp_domain: str
    risk_level: str
    required_permissions: tuple[str, ...]
    classification: str
    preconditions: tuple[str, ...]
    idempotency: str

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["required_permissions"] = list(self.required_permissions)
        result["preconditions"] = list(self.preconditions)
        return result


_LIMIT = {"type": "integer", "minimum": 1, "maximum": 50, "default": 20}
_POS_INT = {"type": "integer", "minimum": 1}
_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_NUM = {"type": "number", "minimum": 0}
_POS_NUM = {"type": "number", "exclusiveMinimum": 0}


def _obj(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


def _read(
    name: str,
    domain: str,
    description: str,
    properties: dict[str, Any],
    permissions: tuple[str, ...],
    required: tuple[str, ...] = (),
    preconditions: tuple[str, ...] = (),
) -> ToolContract:
    return ToolContract(
        name=name,
        version="1.0.0",
        description=description,
        input_schema=_obj(properties, required),
        output_schema={"type": "object", "properties": {"tool": {"const": name}}, "required": ["tool"]},
        erp_domain=domain,
        risk_level="read",
        required_permissions=permissions,
        classification="read",
        preconditions=preconditions or (f"Odoo {domain} models are visible",),
        idempotency="safe; no ERP mutation",
    )


def _write(
    name: str,
    domain: str,
    description: str,
    properties: dict[str, Any],
    permissions: tuple[str, ...],
    required: tuple[str, ...] = (),
    preconditions: tuple[str, ...] = ("valid signed approval bound to exact arguments",),
    idempotency: str = "approval-bound single execution; read-after-write verified",
) -> ToolContract:
    return ToolContract(
        name=name,
        version="1.0.0",
        description=description,
        input_schema=_obj(properties, required),
        output_schema={"type": "object", "properties": {"tool": {"const": name}}, "required": ["tool"]},
        erp_domain=domain,
        risk_level="write",
        required_permissions=permissions,
        classification="write",
        preconditions=preconditions,
        idempotency=idempotency,
    )


_CONTRACTS: tuple[ToolContract, ...] = (
    # --- Purchasing (Phase 1 & 2) ---
    ToolContract(
        name="list_low_stock_products",
        version="1.0.0",
        description="List products whose forecast quantity is below the reordering minimum.",
        input_schema=_obj({"warehouse_id": _POS_INT, "limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
        output_schema={
            "type": "object",
            "properties": {
                "tool": {"const": "list_low_stock_products"},
                "quantity_basis": {"const": "forecast_qty"},
                "products": {"type": "array"},
            },
            "required": ["tool", "quantity_basis", "products"],
        },
        erp_domain="purchasing",
        risk_level="read",
        required_permissions=("stock.read", "product.read"),
        classification="read",
        preconditions=("product.product and stock.warehouse.orderpoint are visible",),
        idempotency="safe; no ERP mutation",
    ),
    _read(
        "get_vendor_options",
        "purchasing",
        "List vendor price and minimum quantity options for one product.",
        {"product_id": _POS_INT},
        ("purchase.read", "product.read"),
        ("product_id",),
        ("product.supplierinfo is visible",),
    ),
    _read(
        "list_open_purchase_lines",
        "purchasing",
        "List open purchase-order lines for replenishment analysis.",
        {"product_id": _POS_INT, "limit": _LIMIT},
        ("purchase.read",),
        preconditions=("purchase.order.line is visible",),
    ),
    _read(
        "search_purchase_orders",
        "purchasing",
        "Search purchase orders and RFQs by reference, vendor, or state.",
        {
            "query": _STR,
            "partner_id": _POS_INT,
            "state": {"type": "string", "enum": ["draft", "sent", "to approve", "purchase", "cancel"]},
            "limit": _LIMIT,
        },
        ("purchase.read",),
        preconditions=("purchase.order is visible",),
    ),
    _read(
        "get_purchase_order",
        "purchasing",
        "Read one purchase order and its lines.",
        {"order_id": _POS_INT},
        ("purchase.read",),
        ("order_id",),
        ("purchase.order is visible",),
    ),
    _write(
        "create_draft_purchase_order",
        "purchasing",
        "Create or verify one approved draft purchase order. No confirmation or vendor transmission.",
        {
            "vendor_id": _POS_INT,
            "company_id": _POS_INT,
            "currency_id": _POS_INT,
            "lines": {
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "items": {
                    "type": "object",
                    "properties": {
                        "product_id": _POS_INT,
                        "uom_id": _POS_INT,
                        "quantity": _POS_NUM,
                        "unit_price": _POS_NUM,
                    },
                    "required": ["product_id", "uom_id", "quantity", "unit_price"],
                },
            },
            "date_planned": _STR,
            "warehouse_id": _POS_INT,
        },
        ("purchase.write",),
        ("vendor_id", "company_id", "currency_id", "lines"),
        ("valid signed approval", "agent_erp_idempotency addon installed on Odoo"),
        "idempotent via x_agent_erp_operation_key unique constraint",
    ),
    # --- Contacts ---
    _read(
        "search_contacts",
        "contacts",
        "Search Odoo contacts and companies by name or email.",
        {"query": _STR, "email": _STR, "companies_only": _BOOL, "active_only": _BOOL, "limit": _LIMIT},
        ("base.read",),
    ),
    _read(
        "get_contact",
        "contacts",
        "Read one contact record by ID.",
        {"contact_id": _POS_INT},
        ("base.read",),
        ("contact_id",),
    ),
    _write(
        "create_contact",
        "contacts",
        "Create one new contact or company in Odoo (requires approval).",
        {
            "name": _STR,
            "email": _STR,
            "phone": _STR,
            "is_company": _BOOL,
            "street": _STR,
            "city": _STR,
            "zip": _STR,
            "country_id": _POS_INT,
            "vat": _STR,
        },
        ("base.write",),
        ("name",),
    ),
    _write(
        "update_contact",
        "contacts",
        "Update contact details on an existing partner record (requires approval).",
        {
            "contact_id": _POS_INT,
            "name": _STR,
            "email": _STR,
            "phone": _STR,
            "street": _STR,
            "city": _STR,
            "zip": _STR,
            "country_id": _POS_INT,
            "vat": _STR,
        },
        ("base.write",),
        ("contact_id",),
    ),
    # --- Sales ---
    _read(
        "search_sales_orders",
        "sales",
        "Search sales quotations and orders by reference, customer, or state.",
        {
            "query": _STR,
            "partner_id": _POS_INT,
            "state": {"type": "string", "enum": ["draft", "sent", "sale", "cancel"]},
            "limit": _LIMIT,
        },
        ("sale.read",),
    ),
    _read(
        "get_sales_order",
        "sales",
        "Read one sales order together with its lines.",
        {"order_id": _POS_INT},
        ("sale.read",),
        ("order_id",),
    ),
    _write(
        "create_draft_sales_order",
        "sales",
        "Create one draft sales quotation (no confirmation or sending; requires approval).",
        {
            "partner_id": _POS_INT,
            "lines": {
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "items": {
                    "type": "object",
                    "properties": {
                        "product_id": _POS_INT,
                        "quantity": _POS_NUM,
                        "price_unit": _NUM,
                        "product_uom_id": _POS_INT,
                        "discount": _NUM,
                        "name": _STR,
                    },
                    "required": ["product_id", "quantity"],
                },
            },
            "company_id": _POS_INT,
            "validity_date": _STR,
            "client_order_ref": _STR,
            "note": _STR,
        },
        ("sale.write",),
        ("partner_id", "lines"),
    ),
    _write(
        "update_draft_sales_order",
        "sales",
        "Update metadata on a draft sales quotation only (requires approval).",
        {"order_id": _POS_INT, "validity_date": _STR, "client_order_ref": _STR, "note": _STR},
        ("sale.write",),
        ("order_id",),
    ),
    # --- Invoicing & Accounting ---
    _read(
        "search_customer_invoices",
        "invoicing",
        "Search customer invoices and credit notes.",
        {
            "query": _STR,
            "partner_id": _POS_INT,
            "state": {"type": "string", "enum": ["draft", "posted", "cancel"]},
            "limit": _LIMIT,
        },
        ("account.read",),
    ),
    _read(
        "search_vendor_bills",
        "invoicing",
        "Search vendor bills and refunds.",
        {
            "query": _STR,
            "partner_id": _POS_INT,
            "state": {"type": "string", "enum": ["draft", "posted", "cancel"]},
            "limit": _LIMIT,
        },
        ("account.read",),
    ),
    _read(
        "get_invoice_or_bill",
        "invoicing",
        "Read one invoice or bill together with its product lines.",
        {"move_id": _POS_INT},
        ("account.read",),
        ("move_id",),
    ),
    _read(
        "search_payments",
        "invoicing",
        "Search customer and vendor payments.",
        {
            "partner_id": _POS_INT,
            "payment_type": {"type": "string", "enum": ["outbound", "inbound"]},
            "state": {"type": "string", "enum": ["draft", "paid", "reconciled", "canceled", "rejected"]},
            "limit": _LIMIT,
        },
        ("account.read",),
    ),
    _read(
        "list_journals",
        "invoicing",
        "List accounting journals.",
        {
            "journal_type": {"type": "string", "enum": ["sale", "purchase", "cash", "bank", "credit", "general"]},
            "limit": _LIMIT,
        },
        ("account.read",),
    ),
    _write(
        "create_draft_customer_invoice",
        "invoicing",
        "Create one draft customer invoice (never posts; requires approval).",
        {
            "partner_id": _POS_INT,
            "lines": {
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "items": {
                    "type": "object",
                    "properties": {
                        "product_id": _POS_INT,
                        "name": _STR,
                        "quantity": _POS_NUM,
                        "price_unit": _NUM,
                        "account_id": _POS_INT,
                    },
                    "required": ["quantity", "price_unit"],
                },
            },
            "invoice_date": _STR,
            "invoice_date_due": _STR,
            "journal_id": _POS_INT,
            "currency_id": _POS_INT,
            "ref": _STR,
        },
        ("account.write",),
        ("partner_id", "lines"),
    ),
    _write(
        "create_draft_vendor_bill",
        "invoicing",
        "Create one draft vendor bill (never posts; requires approval).",
        {
            "partner_id": _POS_INT,
            "lines": {
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "items": {
                    "type": "object",
                    "properties": {
                        "product_id": _POS_INT,
                        "name": _STR,
                        "quantity": _POS_NUM,
                        "price_unit": _NUM,
                        "account_id": _POS_INT,
                    },
                    "required": ["quantity", "price_unit"],
                },
            },
            "invoice_date": _STR,
            "invoice_date_due": _STR,
            "journal_id": _POS_INT,
            "currency_id": _POS_INT,
            "ref": _STR,
        },
        ("account.write",),
        ("partner_id", "lines"),
    ),
    _write(
        "create_draft_payment",
        "invoicing",
        "Create one draft payment record (never posts or reconciles; requires approval).",
        {
            "partner_id": _POS_INT,
            "amount": _POS_NUM,
            "payment_type": {"type": "string", "enum": ["outbound", "inbound"]},
            "partner_type": {"type": "string", "enum": ["customer", "supplier"]},
            "journal_id": _POS_INT,
            "date": _STR,
            "currency_id": _POS_INT,
            "memo": _STR,
        },
        ("account.write",),
        ("partner_id", "amount", "payment_type", "partner_type", "journal_id"),
    ),
    # --- Inventory & Products ---
    _read(
        "search_products",
        "inventory",
        "Search active products with on-hand, free, and forecast stock quantities.",
        {"query": _STR, "active_only": _BOOL, "limit": _LIMIT},
        ("product.read", "stock.read"),
    ),
    _read(
        "get_product",
        "inventory",
        "Read one product variant with stock metrics.",
        {"product_id": _POS_INT},
        ("product.read", "stock.read"),
        ("product_id",),
    ),
    _read(
        "search_stock_quants",
        "inventory",
        "Search stock quantities by product or location.",
        {"product_id": _POS_INT, "location_id": _POS_INT, "limit": _LIMIT},
        ("stock.read",),
    ),
    _read(
        "search_inventory_transfers",
        "inventory",
        "Search inventory transfers/pickings by reference, state, or partner.",
        {
            "query": _STR,
            "state": {"type": "string", "enum": ["draft", "waiting", "confirmed", "assigned", "done", "cancel"]},
            "partner_id": _POS_INT,
            "limit": _LIMIT,
        },
        ("stock.read",),
    ),
    _read(
        "list_warehouses_and_locations",
        "inventory",
        "List warehouses and internal stock locations.",
        {"limit": _LIMIT},
        ("stock.read",),
    ),
    _read(
        "get_product_template",
        "inventory",
        "Read one product template by ID.",
        {"product_template_id": _POS_INT},
        ("product.read",),
        ("product_template_id",),
    ),
    _write(
        "create_product",
        "inventory",
        "Create one product template in Odoo (requires approval).",
        {
            "name": _STR,
            "product_type": {"type": "string", "enum": ["consu", "service", "combo"]},
            "default_code": _STR,
            "barcode": _STR,
            "list_price": _NUM,
            "standard_price": _NUM,
            "uom_id": _POS_INT,
            "categ_id": _POS_INT,
            "sale_ok": _BOOL,
            "purchase_ok": _BOOL,
        },
        ("product.write",),
        ("name",),
    ),
    _write(
        "update_product",
        "inventory",
        "Update product template fields (requires approval).",
        {
            "product_template_id": _POS_INT,
            "name": _STR,
            "default_code": _STR,
            "barcode": _STR,
            "list_price": _NUM,
            "standard_price": _NUM,
            "sale_ok": _BOOL,
            "purchase_ok": _BOOL,
        },
        ("product.write",),
        ("product_template_id",),
    ),
    _write(
        "create_draft_inventory_transfer",
        "inventory",
        "Create one draft inventory transfer with stock moves (never validates; requires approval).",
        {
            "picking_type_id": _POS_INT,
            "location_id": _POS_INT,
            "location_dest_id": _POS_INT,
            "moves": {
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "items": {
                    "type": "object",
                    "properties": {
                        "product_id": _POS_INT,
                        "quantity": _POS_NUM,
                        "uom_id": _POS_INT,
                    },
                    "required": ["product_id", "quantity", "uom_id"],
                },
            },
            "partner_id": _POS_INT,
            "origin": _STR,
            "scheduled_date": _STR,
        },
        ("stock.write",),
        ("picking_type_id", "location_id", "location_dest_id", "moves"),
    ),
    # --- Manufacturing ---
    _read(
        "search_manufacturing_orders",
        "manufacturing",
        "Search manufacturing orders by reference, product, or state.",
        {
            "query": _STR,
            "product_id": _POS_INT,
            "state": {"type": "string", "enum": ["draft", "confirmed", "progress", "to_close", "done", "cancel"]},
            "limit": _LIMIT,
        },
        ("mrp.read",),
    ),
    _read(
        "get_manufacturing_order",
        "manufacturing",
        "Read one manufacturing order.",
        {"order_id": _POS_INT},
        ("mrp.read",),
        ("order_id",),
    ),
    _read(
        "search_bills_of_material",
        "manufacturing",
        "Search Bills of Material (BoMs) by product template or code.",
        {"product_tmpl_id": _POS_INT, "code": _STR, "limit": _LIMIT},
        ("mrp.read",),
    ),
    _write(
        "create_draft_manufacturing_order",
        "manufacturing",
        "Create one draft manufacturing order (never confirms; requires approval).",
        {
            "product_id": _POS_INT,
            "product_qty": _POS_NUM,
            "uom_id": _POS_INT,
            "bom_id": _POS_INT,
            "date_start": _STR,
            "origin": _STR,
            "company_id": _POS_INT,
        },
        ("mrp.write",),
        ("product_id", "product_qty", "uom_id"),
    ),
    _write(
        "update_draft_manufacturing_order",
        "manufacturing",
        "Update quantity, start date, or origin on a draft manufacturing order (requires approval).",
        {"order_id": _POS_INT, "product_qty": _POS_NUM, "date_start": _STR, "origin": _STR},
        ("mrp.write",),
        ("order_id",),
    ),
    # --- Projects ---
    _read(
        "search_projects",
        "projects",
        "Search active Odoo projects by name.",
        {"query": _STR, "active_only": _BOOL, "limit": _LIMIT},
        ("project.read",),
    ),
    _read(
        "search_project_tasks",
        "projects",
        "Search project tasks by name or project.",
        {"query": _STR, "project_id": _POS_INT, "active_only": _BOOL, "limit": _LIMIT},
        ("project.read",),
    ),
    _read(
        "get_project_task",
        "projects",
        "Read one project task by ID.",
        {"task_id": _POS_INT},
        ("project.read",),
        ("task_id",),
    ),
    _write(
        "create_project",
        "projects",
        "Create one new project in Odoo (requires approval).",
        {
            "name": _STR,
            "partner_id": _POS_INT,
            "user_id": _POS_INT,
            "date_start": _STR,
            "date": _STR,
            "privacy_visibility": {
                "type": "string",
                "enum": ["followers", "invited_users", "employees", "portal"],
            },
            "description": _STR,
        },
        ("project.write",),
        ("name",),
    ),
    _write(
        "create_project_task",
        "projects",
        "Create one new task in a project (requires approval).",
        {
            "name": _STR,
            "project_id": _POS_INT,
            "partner_id": _POS_INT,
            "priority": {"type": "string", "enum": ["0", "1", "2", "3"]},
            "date_deadline": _STR,
            "description": _STR,
        },
        ("project.write",),
        ("name",),
    ),
    _write(
        "update_project_task",
        "projects",
        "Update task title, priority, deadline, or description (requires approval).",
        {
            "task_id": _POS_INT,
            "name": _STR,
            "priority": {"type": "string", "enum": ["0", "1", "2", "3"]},
            "date_deadline": _STR,
            "description": _STR,
        },
        ("project.write",),
        ("task_id",),
    ),
    # --- Expenses ---
    _read(
        "search_expenses",
        "expenses",
        "Search employee expenses by description, employee, or state.",
        {
            "query": _STR,
            "employee_id": _POS_INT,
            "state": {
                "type": "string",
                "enum": ["draft", "submitted", "approved", "posted", "in_payment", "paid", "refused"],
            },
            "limit": _LIMIT,
        },
        ("hr_expense.read",),
    ),
    _read(
        "get_expense",
        "expenses",
        "Read one expense record by ID.",
        {"expense_id": _POS_INT},
        ("hr_expense.read",),
        ("expense_id",),
    ),
    _write(
        "create_draft_expense",
        "expenses",
        "Create one draft expense (never submits or approves; requires approval).",
        {
            "name": _STR,
            "employee_id": _POS_INT,
            "currency_id": _POS_INT,
            "quantity": _POS_NUM,
            "total_amount_currency": _NUM,
            "price_unit": _NUM,
            "product_id": _POS_INT,
            "date": _STR,
            "payment_mode": {"type": "string", "enum": ["own_account", "company_account"]},
            "description": _STR,
        },
        ("hr_expense.write",),
        ("name", "employee_id", "currency_id"),
    ),
    _write(
        "update_draft_expense",
        "expenses",
        "Update fields on a draft expense only (requires approval).",
        {
            "expense_id": _POS_INT,
            "name": _STR,
            "quantity": _POS_NUM,
            "total_amount_currency": _NUM,
            "date": _STR,
            "description": _STR,
        },
        ("hr_expense.write",),
        ("expense_id",),
    ),
    # --- Recruitment ---
    _read(
        "search_open_positions",
        "recruitment",
        "Search open recruitment job positions.",
        {"query": _STR, "department_id": _POS_INT, "limit": _LIMIT},
        ("hr_recruitment.read",),
    ),
    _read(
        "get_job_position",
        "recruitment",
        "Read one recruitment job position by ID.",
        {"job_id": _POS_INT},
        ("hr_recruitment.read",),
        ("job_id",),
    ),
    _read(
        "search_applicants",
        "recruitment",
        "Search recruitment applicants by name or job position.",
        {"query": _STR, "job_id": _POS_INT, "active_only": _BOOL, "limit": _LIMIT},
        ("hr_recruitment.read",),
    ),
    _read(
        "get_applicant",
        "recruitment",
        "Read one applicant record by ID.",
        {"applicant_id": _POS_INT},
        ("hr_recruitment.read",),
        ("applicant_id",),
    ),
    _write(
        "create_job_position",
        "recruitment",
        "Create one new recruitment job position (requires approval).",
        {
            "name": _STR,
            "department_id": _POS_INT,
            "company_id": _POS_INT,
            "no_of_recruitment": _POS_INT,
            "description": _STR,
        },
        ("hr_recruitment.write",),
        ("name",),
    ),
    _write(
        "update_job_position",
        "recruitment",
        "Update an existing job position (requires approval).",
        {
            "job_id": _POS_INT,
            "name": _STR,
            "department_id": _POS_INT,
            "no_of_recruitment": _POS_INT,
            "description": _STR,
        },
        ("hr_recruitment.write",),
        ("job_id",),
    ),
    _write(
        "create_applicant",
        "recruitment",
        "Create one recruitment applicant (requires approval).",
        {
            "partner_name": _STR,
            "email_from": _STR,
            "partner_phone": _STR,
            "job_id": _POS_INT,
            "department_id": _POS_INT,
            "priority": {"type": "string", "enum": ["0", "1", "2", "3"]},
        },
        ("hr_recruitment.write",),
        ("partner_name",),
    ),
    _write(
        "update_applicant",
        "recruitment",
        "Update applicant contact details, job, or priority (requires approval).",
        {
            "applicant_id": _POS_INT,
            "partner_name": _STR,
            "email_from": _STR,
            "partner_phone": _STR,
            "job_id": _POS_INT,
            "priority": {"type": "string", "enum": ["0", "1", "2", "3"]},
        },
        ("hr_recruitment.write",),
        ("applicant_id",),
    ),
    # --- HR (Users, Employees, Departments, Attendance) ---
    _read(
        "search_users",
        "hr",
        "Search Odoo user accounts (safe fields only: id, name, login, email, partner_id, company_id).",
        {"query": _STR, "active_only": _BOOL, "limit": _LIMIT},
        ("base.read",),
    ),
    _read(
        "search_employees",
        "hr",
        "Search active employees by name or department.",
        {"query": _STR, "department_id": _POS_INT, "active_only": _BOOL, "limit": _LIMIT},
        ("hr.read",),
    ),
    _read(
        "get_employee",
        "hr",
        "Read one employee record by ID.",
        {"employee_id": _POS_INT},
        ("hr.read",),
        ("employee_id",),
    ),
    _read(
        "list_departments",
        "hr",
        "List active departments.",
        {"query": _STR, "limit": _LIMIT},
        ("hr.read",),
    ),
    _read(
        "search_attendance",
        "hr",
        "Search employee attendance check-in/check-out records.",
        {"employee_id": _POS_INT, "limit": _LIMIT},
        ("hr_attendance.read",),
    ),
    _write(
        "create_employee",
        "hr",
        "Create one employee record (requires approval).",
        {
            "name": _STR,
            "job_title": _STR,
            "work_email": _STR,
            "work_phone": _STR,
            "department_id": _POS_INT,
            "job_id": _POS_INT,
            "parent_id": _POS_INT,
            "company_id": _POS_INT,
        },
        ("hr.write",),
        ("name",),
    ),
    _write(
        "update_employee",
        "hr",
        "Update employee details (requires approval).",
        {
            "employee_id": _POS_INT,
            "job_title": _STR,
            "work_email": _STR,
            "work_phone": _STR,
            "department_id": _POS_INT,
            "job_id": _POS_INT,
            "parent_id": _POS_INT,
        },
        ("hr.write",),
        ("employee_id",),
    ),
    _write(
        "create_department",
        "hr",
        "Create one department (requires approval).",
        {"name": _STR, "manager_id": _POS_INT, "parent_id": _POS_INT, "company_id": _POS_INT},
        ("hr.write",),
        ("name",),
    ),
    _write(
        "create_attendance_entry",
        "hr",
        "Create one attendance check-in/check-out record (requires approval).",
        {"employee_id": _POS_INT, "check_in": _STR, "check_out": _STR},
        ("hr_attendance.write",),
        ("employee_id", "check_in"),
    ),
    # --- Calendar ---
    _read(
        "search_calendar_events",
        "calendar",
        "Search calendar events by title or start datetime.",
        {"query": _STR, "start_after": _STR, "limit": _LIMIT},
        ("calendar.read",),
    ),
    _read(
        "get_calendar_event",
        "calendar",
        "Read one calendar event by ID.",
        {"event_id": _POS_INT},
        ("calendar.read",),
        ("event_id",),
    ),
    _write(
        "create_calendar_event",
        "calendar",
        "Create one calendar event (requires approval).",
        {
            "name": _STR,
            "start": _STR,
            "stop": _STR,
            "allday": _BOOL,
            "location": _STR,
            "description": _STR,
            "partner_ids": {"type": "array", "items": _POS_INT, "maxItems": 50},
            "privacy": {"type": "string", "enum": ["public", "private", "confidential", "members_only"]},
            "show_as": {"type": "string", "enum": ["free", "busy"]},
        },
        ("calendar.write",),
        ("name", "start", "stop"),
    ),
    _write(
        "update_calendar_event",
        "calendar",
        "Update fields on a calendar event (requires approval).",
        {
            "event_id": _POS_INT,
            "name": _STR,
            "start": _STR,
            "stop": _STR,
            "location": _STR,
            "description": _STR,
            "show_as": {"type": "string", "enum": ["free", "busy"]},
        },
        ("calendar.write",),
        ("event_id",),
    ),
)

_SEARCH_TOOLS_WITH_OPTIONS = frozenset(
    {
        "search_purchase_orders",
        "search_contacts",
        "search_sales_orders",
        "search_customer_invoices",
        "search_vendor_bills",
        "search_products",
        "search_inventory_transfers",
        "search_manufacturing_orders",
        "search_projects",
        "search_project_tasks",
        "search_expenses",
        "search_open_positions",
        "search_applicants",
        "search_users",
        "search_employees",
        "search_attendance",
        "search_calendar_events",
    }
)

_SEARCH_TOOLS_WITH_DATES = frozenset(
    {
        "search_purchase_orders",
        "search_sales_orders",
        "search_customer_invoices",
        "search_vendor_bills",
        "search_inventory_transfers",
        "search_manufacturing_orders",
        "search_project_tasks",
        "search_expenses",
        "search_attendance",
        "search_calendar_events",
    }
)

_EXTRA_SEARCH_PROPERTIES: dict[str, Any] = {
    "offset": {"type": "integer", "minimum": 0, "maximum": 10000, "default": 0},
    "order": {"type": "string", "description": "Sort clause like 'name asc' or 'id desc' (allowlisted fields only)."},
    "fields": {"type": "array", "items": _STR, "description": "Subset of allowed fields to return ('id' always kept)."},
    "filters": {
        "type": "array",
        "maxItems": 10,
        "items": {
            "type": "object",
            "properties": {
                "field": _STR,
                "op": {
                    "type": "string",
                    "enum": ["=", "!=", "<", "<=", ">", ">=", "ilike", "not ilike", "in", "not in"],
                },
                "value": {},
            },
            "required": ["field", "op", "value"],
        },
        "description": "Extra validated filter clauses (allowlisted fields and operators only).",
    },
}

_ENHANCED_DESCRIPTIONS: dict[str, str] = {
    "list_low_stock_products": (
        "Find products whose forecast stock is below reordering minimum. "
        "Chain with get_vendor_options before drafting a purchase order."
    ),
    "get_vendor_options": (
        "List verified supplier prices, MOQs, and lead times for a product_id. Use before create_draft_purchase_order."
    ),
    "search_contacts": (
        "Search Odoo contacts/companies by partial name or email with pagination, sorting, field selection, "
        "and filters. Use first to find contact_id/partner_id/vendor_id before updating or creating orders."
    ),
    "search_products": (
        "Search product variants by partial name with pagination, sorting, field selection, and filters. "
        "Use first to resolve product_id before creating sales, purchase, or transfer drafts."
    ),
    "search_users": (
        "Search Odoo user accounts (safe fields: id, name, login, email, partner_id, company_id) "
        "with pagination, sorting, field selection, and filters. Use before creating an employee for a user."
    ),
    "search_employees": (
        "Search active employees by partial name or department with pagination, sorting, field selection, "
        "and filters. Use first to resolve employee_id before updating or logging expenses/attendance."
    ),
    "create_draft_purchase_order": (
        "Create one approved draft PO (never confirms or sends). Requires vendor_id, company_id, currency_id, "
        "and lines[{product_id, uom_id, quantity, unit_price}]. Lookup IDs via search/vendor tools first."
    ),
    "update_contact": (
        "Update an existing contact (requires approval). Lookup contact_id with search_contacts first; "
        'pass "" to clear an optional text field.'
    ),
    "update_product": (
        "Update a product template (requires approval). Use product_template_id (not variant ID); "
        'pass "" to clear optional text fields.'
    ),
}


def _enrich_contract(contract: ToolContract) -> ToolContract:
    description = _ENHANCED_DESCRIPTIONS.get(contract.name, contract.description)
    input_schema = contract.input_schema
    if contract.name in _SEARCH_TOOLS_WITH_OPTIONS:
        props = dict(input_schema.get("properties", {}))
        if contract.name in _SEARCH_TOOLS_WITH_DATES:
            props.setdefault("date_from", {"type": "string", "description": "Inclusive start date/datetime (ISO)."})
            props.setdefault("date_to", {"type": "string", "description": "Inclusive end date/datetime (ISO)."})
        for k, v in _EXTRA_SEARCH_PROPERTIES.items():
            props.setdefault(k, v)
        input_schema = {**input_schema, "properties": props}
        if contract.name not in _ENHANCED_DESCRIPTIONS:
            suffix = " Supports pagination (limit/offset), sorting (order), field selection, and extra filters."
            if contract.name in _SEARCH_TOOLS_WITH_DATES:
                suffix = (
                    " Supports date ranges (date_from/date_to), pagination (limit/offset), "
                    "sorting (order), field selection, and extra filters."
                )
            description = description.rstrip(".") + "." + suffix
    if description == contract.description and input_schema is contract.input_schema:
        return contract
    return ToolContract(
        name=contract.name,
        version=contract.version,
        description=description,
        input_schema=input_schema,
        output_schema=contract.output_schema,
        erp_domain=contract.erp_domain,
        risk_level=contract.risk_level,
        required_permissions=contract.required_permissions,
        classification=contract.classification,
        preconditions=contract.preconditions,
        idempotency=contract.idempotency,
    )


TOOL_REGISTRY: dict[str, ToolContract] = {contract.name: _enrich_contract(contract) for contract in _CONTRACTS}


def list_tools(*, domain: str | None = None, risk_level: str | None = None) -> list[ToolContract]:
    items = []
    for contract in TOOL_REGISTRY.values():
        if domain and contract.erp_domain != domain:
            continue
        if risk_level and contract.risk_level != risk_level:
            continue
        items.append(contract)
    return items


def list_domains() -> list[str]:
    return sorted({contract.erp_domain for contract in TOOL_REGISTRY.values()})
