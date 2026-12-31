"""Real business precondition checks run immediately before approved writes execute."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

from .state import AgentState

ReadFn = Callable[[str, dict[str, Any]], dict[str, Any]]

UPDATE_GETTERS: dict[str, tuple[str, str]] = {
    "update_contact": ("get_contact", "contact_id"),
    "update_product": ("get_product_template", "product_template_id"),
    "update_draft_sales_order": ("get_sales_order", "order_id"),
    "update_draft_manufacturing_order": ("get_manufacturing_order", "order_id"),
    "update_project_task": ("get_project_task", "task_id"),
    "update_draft_expense": ("get_expense", "expense_id"),
    "update_job_position": ("get_job_position", "job_id"),
    "update_applicant": ("get_applicant", "applicant_id"),
    "update_employee": ("get_employee", "employee_id"),
    "update_calendar_event": ("get_calendar_event", "event_id"),
}

DRAFT_ONLY_UPDATES = {"update_draft_sales_order", "update_draft_manufacturing_order", "update_draft_expense"}


def _extract_record(result: dict[str, Any]) -> dict[str, Any] | None:
    for key, value in result.items():
        if key in {"tool", "status", "operation_key"}:
            continue
        if isinstance(value, dict):
            return value
    return None


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = Decimal(str(value))
        return dec if dec.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def recheck_write_preconditions(
    read_tool: ReadFn,
    state: AgentState,
    *,
    available_read_tools: set[str] | None = None,
) -> dict[str, Any]:
    """Recheck record state, concurrent field changes, stock, and vendor price before writing."""
    tool_name = str(state.get("selected_tool") or "")
    arguments = state.get("tool_arguments") or {}
    preconditions = state.get("preconditions") or {}

    def can_read(name: str) -> bool:
        return available_read_tools is None or name in available_read_tools

    # 1. Record state & concurrent edit check for update_* tools
    getter = UPDATE_GETTERS.get(tool_name)
    if getter is not None:
        getter_name, id_param = getter
        rec_id = arguments.get(id_param)
        if isinstance(rec_id, int) and not isinstance(rec_id, bool) and can_read(getter_name):
            try:
                current_res = read_tool(getter_name, {id_param: rec_id})
                current = _extract_record(current_res)
            except Exception as error:
                return {"ok": False, "reason": f"Could not recheck {tool_name} target record: {error}"}
            if current is None:
                return {"ok": False, "reason": f"Target record {rec_id} could not be read before update."}

            if tool_name in DRAFT_ONLY_UPDATES and current.get("state") != "draft":
                return {
                    "ok": False,
                    "reason": (
                        f"Record #{rec_id} is now in state {current.get('state')!r} (no longer draft); approval voided."
                    ),
                }

            previous = preconditions.get("previous_values") or {}
            changed = [
                field_name
                for field_name, old_val in previous.items()
                if field_name in current and current[field_name] != old_val
            ]
            if changed:
                return {
                    "ok": False,
                    "reason": (f"Record #{rec_id} changed after approval ({', '.join(changed)}); approval voided."),
                }

    # 2. Stock & vendor-price check for draft purchase orders
    if tool_name == "create_draft_purchase_order":
        lines = arguments.get("lines") or []
        for line in lines:
            if not isinstance(line, dict):
                continue
            product_id = line.get("product_id")
            if not isinstance(product_id, int) or isinstance(product_id, bool):
                continue

            if "expected_min_qty" in preconditions and can_read("get_product"):
                try:
                    prod = _extract_record(read_tool("get_product", {"product_id": product_id}))
                    if prod is not None:
                        available = _to_decimal(prod.get("virtual_available"))
                        threshold = _to_decimal(preconditions["expected_min_qty"])
                        if available is not None and threshold is not None and available >= threshold:
                            return {
                                "ok": False,
                                "reason": (
                                    f"Product #{product_id} forecast stock is now {available} "
                                    f"(above {threshold}); approval voided."
                                ),
                            }
                except Exception as error:
                    return {"ok": False, "reason": f"Could not recheck stock for product #{product_id}: {error}"}

            vendor_id = arguments.get("vendor_id")
            saved_prices = preconditions.get("vendor_list_prices") or {}
            expected_price = _to_decimal(saved_prices.get(str(product_id)))
            if isinstance(vendor_id, int) and expected_price is not None and can_read("get_vendor_options"):
                try:
                    vendor_res = read_tool("get_vendor_options", {"product_id": product_id})
                    vendors = vendor_res.get("vendors") or []
                    matching = []
                    for row in vendors:
                        partner = row.get("partner_id")
                        pid = partner[0] if isinstance(partner, list) and partner else partner
                        if pid == vendor_id:
                            matching.append(row)
                    if matching:
                        live_price = _to_decimal(matching[0].get("price"))
                        if live_price is not None and live_price != expected_price:
                            return {
                                "ok": False,
                                "reason": (
                                    f"Vendor #{vendor_id} list price for product #{product_id} changed "
                                    f"from {expected_price} to {live_price}; approval voided."
                                ),
                            }
                except Exception as error:
                    return {"ok": False, "reason": f"Could not recheck vendor price: {error}"}

    return {"ok": True}
