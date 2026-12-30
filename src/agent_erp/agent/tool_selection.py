"""Intent/domain classification and strict tool allowlist filtering."""

from __future__ import annotations

from agent_erp.tools.registry import TOOL_REGISTRY, ToolContract

DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "purchasing": ("purchase", "po ", "reorder", "replenish", "low stock", "vendor option", "supplier"),
    "sales": ("sale", "sales order", "quotation", "quote", "so "),
    "invoicing": ("invoice", "bill", "payment", "journal", "credit note", "accounting", "overdue"),
    "inventory": ("stock", "product", "warehouse", "location", "transfer", "picking", "inventory", "quant"),
    "manufacturing": ("manufactur", "mrp", "bom", "bill of material", "production"),
    "projects": ("project", "task", "deadline", "milestone"),
    "expenses": ("expense", "receipt", "reimburs"),
    "recruitment": ("recruit", "job position", "applicant", "candidate", "hiring", "open position"),
    "hr": ("employee", "department", "attendance", "check in", "check-in", "staff"),
    "calendar": ("calendar", "meeting", "event", "schedule", "appointment"),
    "contacts": ("contact", "partner", "customer", "company", "address", "email", "phone"),
}

WRITE_VERBS = ("create", "add", "new", "make", "update", "edit", "change", "schedule", "log", "prepare", "draft")
OUT_OF_SCOPE_KEYWORDS = ("delete", "unlink", "drop ", "post invoice", "confirm order", "send to vendor", "reconcile")


def classify_domain(user_request: str) -> str:
    text = f" {(user_request or '').lower()} "
    best_domain = "inventory"
    best_score = 0
    for domain, keywords in DOMAIN_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in text)
        if score > best_score:
            best_score = score
            best_domain = domain
    return best_domain if best_score > 0 else "unknown"


def is_write_request(user_request: str) -> bool:
    text = (user_request or "").lower()
    return any(verb in text for verb in WRITE_VERBS)


def is_out_of_scope_request(user_request: str) -> bool:
    text = (user_request or "").lower()
    return any(kw in text for kw in OUT_OF_SCOPE_KEYWORDS)


def select_allowed_tools(domain: str, *, include_writes: bool = True) -> list[ToolContract]:
    """Return explicitly registered tools allowed for the given domain."""
    if domain == "unknown":
        return []
    allowed: list[ToolContract] = []
    for contract in TOOL_REGISTRY.values():
        if contract.erp_domain != domain:
            continue
        if not include_writes and contract.risk_level == "write":
            continue
        allowed.append(contract)
    return allowed


def is_tool_allowed(tool_name: str, allowed_tools: list[str]) -> bool:
    return tool_name in TOOL_REGISTRY and tool_name in allowed_tools
