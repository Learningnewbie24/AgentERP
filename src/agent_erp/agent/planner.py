"""Lightweight intent classification and multi-step workflow planner."""

from __future__ import annotations

import re

from .task_context import PlanStep, TaskContext

_DOMAIN_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("purchasing", ("purchase", "po", "rfq", "vendor", "supplier", "reorder", "replenish", "low stock")),
    ("inventory", ("inventory", "inven", "product", "item", "stock", "warehouse", "location", "transfer", "sku")),
    ("contacts", ("contact", "partner", "customer", "company", "email", "phone", "address")),
    ("sales", ("sales", "sale order", "so", "quotation", "quote")),
    ("invoicing", ("invoice", "bill", "payment", "journal", "overdue", "accounting", "unpaid")),
    ("manufacturing", ("manufacturing", "mrp", "bom", "bill of material", "production")),
    ("projects", ("project", "task", "deadline")),
    ("expenses", ("expense", "receipt", "reimbursement")),
    ("recruitment", ("recruitment", "applicant", "candidate", "job position", "open position", "hiring", "hire")),
    ("hr", ("employee", "staff", "department", "attendance", "user profile", "user account", "users")),
    ("calendar", ("calendar", "event", "meeting", "schedule")),
)

_PRIMARY_SEARCH_TOOL: dict[str, str] = {
    "purchasing": "search_purchase_orders",
    "inventory": "search_products",
    "contacts": "search_contacts",
    "sales": "search_sales_orders",
    "invoicing": "search_customer_invoices",
    "manufacturing": "search_manufacturing_orders",
    "projects": "search_project_tasks",
    "expenses": "search_expenses",
    "recruitment": "search_applicants",
    "hr": "search_employees",
    "calendar": "search_calendar_events",
}

_UPDATE_WORD_RE = re.compile(r"\b(update|edit|change|rename|set|clear|remove|modify)\b", re.IGNORECASE)
_CREATE_WORD_RE = re.compile(r"\b(create|add|new|draft|make|prepare|schedule|log|book)\b", re.IGNORECASE)
_LOW_STOCK_RE = re.compile(r"\b(low\s+stock|reorder|replenish|below\s+min)\b", re.IGNORECASE)
_VENDOR_RE = re.compile(r"\b(vendor|supplier)\b", re.IGNORECASE)
_USER_TO_EMPLOYEE_RE = re.compile(r"\buser\b.*\bemployee\b|\bemployee\b.*\buser\b", re.IGNORECASE)
_PAYMENT_RE = re.compile(r"\bpayments?\b", re.IGNORECASE)
_BILL_RE = re.compile(r"\bbills?\b", re.IGNORECASE)
_PROJECT_ONLY_RE = re.compile(r"\bprojects?\b", re.IGNORECASE)
_TASK_RE = re.compile(r"\btasks?\b", re.IGNORECASE)
_POSITION_RE = re.compile(r"\b(job|position|role)\b", re.IGNORECASE)


def detect_domains(user_request: str, history_text: str = "") -> list[str]:
    text = f" {user_request} ".lower()
    matched: list[str] = []
    for domain, keywords in _DOMAIN_KEYWORDS:
        for kw in keywords:
            if re.search(rf"\b{re.escape(kw)}s?\b", text):
                matched.append(domain)
                break
    if not matched and history_text:
        hist = f" {history_text} ".lower()
        for domain, keywords in _DOMAIN_KEYWORDS:
            for kw in keywords:
                if re.search(rf"\b{re.escape(kw)}s?\b", hist):
                    matched.append(domain)
                    break
    return matched


def build_task_context(user_request: str, history_text: str = "") -> TaskContext:
    """Analyze user goal and build a structured TaskContext with an ordered multi-step plan."""
    text = (user_request or "").strip()
    domains = detect_domains(text, history_text)
    wants_update = bool(_UPDATE_WORD_RE.search(text))
    wants_create = bool(_CREATE_WORD_RE.search(text))
    lower = text.lower()
    steps: list[PlanStep] = []

    # 1. Replenishment / low-stock -> vendor options -> draft PO sequence
    if _LOW_STOCK_RE.search(text):
        steps.append(
            PlanStep(
                id="s1",
                description="List products below reordering minimum",
                tool_hint="list_low_stock_products",
            )
        )
        if _VENDOR_RE.search(text) or wants_create:
            steps.append(
                PlanStep(
                    id="s2",
                    description="Fetch vendor pricing and MOQ options for low-stock item",
                    tool_hint="get_vendor_options",
                    depends_on=["s1"],
                )
            )
        if wants_create:
            steps.append(
                PlanStep(
                    id="s3",
                    description="Prepare approval-gated draft purchase order",
                    tool_hint="create_draft_purchase_order",
                    depends_on=["s2"],
                )
            )
        return TaskContext(
            goal=text,
            intent="replenishment_workflow" if wants_create else "low_stock_analysis",
            domains=list(dict.fromkeys(["purchasing", "inventory", *domains])),
            steps=steps,
        )

    # 2. User profile -> create employee sequence
    if _USER_TO_EMPLOYEE_RE.search(text) and wants_create:
        steps = [
            PlanStep(id="s1", description="Look up Odoo user profile", tool_hint="search_users"),
            PlanStep(
                id="s2",
                description="Prepare approval-gated employee creation",
                tool_hint="create_employee",
                depends_on=["s1"],
            ),
        ]
        return TaskContext(goal=text, intent="user_to_employee", domains=["hr"], steps=steps)

    # 3. Lookup -> Update sequence for common entities
    if wants_update and domains:
        primary = domains[0]
        lookup_map = {
            "contacts": ("search_contacts", "update_contact"),
            "inventory": ("search_products", "update_product"),
            "sales": ("search_sales_orders", "update_draft_sales_order"),
            "manufacturing": ("search_manufacturing_orders", "update_draft_manufacturing_order"),
            "projects": ("search_project_tasks", "update_project_task"),
            "expenses": ("search_expenses", "update_draft_expense"),
            "recruitment": (
                ("search_open_positions", "update_job_position")
                if _POSITION_RE.search(text)
                else ("search_applicants", "update_applicant")
            ),
            "hr": ("search_employees", "update_employee"),
            "calendar": ("search_calendar_events", "update_calendar_event"),
        }
        pair = lookup_map.get(primary)
        if pair is not None:
            lookup_tool, write_tool = pair
            # Skip lookup step hint only when user already gave an explicit numeric ID? Keep hint for clarity.
            if not re.search(
                r"\b(?:id\s*#?|#|\bcontact|\border|\btask|\bevent|\bemployee|\bapplicant|\bjob)\s+\d+\b", lower
            ):
                steps.append(PlanStep(id="s1", description=f"Find target {primary} record", tool_hint=lookup_tool))
                steps.append(
                    PlanStep(
                        id="s2",
                        description=f"Prepare approval-gated update ({write_tool})",
                        tool_hint=write_tool,
                        depends_on=["s1"],
                    )
                )
            else:
                steps.append(
                    PlanStep(
                        id="s1",
                        description=f"Prepare approval-gated update ({write_tool})",
                        tool_hint=write_tool,
                    )
                )
            return TaskContext(goal=text, intent="lookup_and_update", domains=domains, steps=steps)

    # 4. Combined invoicing / multi-domain reads (e.g., invoices + payments, projects + tasks)
    if "invoicing" in domains and _PAYMENT_RE.search(text):
        inv_tool = "search_vendor_bills" if _BILL_RE.search(text) else "search_customer_invoices"
        steps.append(PlanStep(id="s1", description="Search invoices or bills", tool_hint=inv_tool))
        steps.append(PlanStep(id="s2", description="Search matching payments", tool_hint="search_payments"))
        return TaskContext(goal=text, intent="multi_step_read", domains=domains, steps=steps)

    if len(domains) > 1 and not wants_create:
        for idx, dom in enumerate(domains[:3], start=1):
            hint = _PRIMARY_SEARCH_TOOL.get(dom, "")
            if dom == "invoicing" and _BILL_RE.search(text):
                hint = "search_vendor_bills"
            elif dom == "projects" and _PROJECT_ONLY_RE.search(text) and not _TASK_RE.search(text):
                hint = "search_projects"
            if hint:
                steps.append(PlanStep(id=f"s{idx}", description=f"Inspect {dom} records", tool_hint=hint))
        if steps:
            return TaskContext(goal=text, intent="multi_step_read", domains=domains, steps=steps)

    # 5. Single-domain create or search
    if wants_create and domains:
        return TaskContext(goal=text, intent="create_draft", domains=domains, steps=[])

    if domains:
        dom = domains[0]
        hint = _PRIMARY_SEARCH_TOOL.get(dom, "")
        if dom == "invoicing" and _BILL_RE.search(text):
            hint = "search_vendor_bills"
        elif dom == "invoicing" and _PAYMENT_RE.search(text):
            hint = "search_payments"
        elif dom == "projects" and _PROJECT_ONLY_RE.search(text) and not _TASK_RE.search(text):
            hint = "search_projects"
        elif dom == "recruitment" and _POSITION_RE.search(text):
            hint = "search_open_positions"
        if hint:
            steps.append(PlanStep(id="s1", description=f"Search {dom} records", tool_hint=hint))
        return TaskContext(goal=text, intent="search_and_summarize", domains=domains, steps=steps)

    return TaskContext(goal=text, intent="general", domains=[], steps=[])
