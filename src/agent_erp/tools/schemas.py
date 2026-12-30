"""Pydantic business schemas and signature builders derived from TOOL_REGISTRY."""

from __future__ import annotations

import inspect
from typing import Any, Literal

from pydantic import BaseModel, Field

from .registry import ToolContract


class PurchaseOrderLine(BaseModel):
    product_id: int = Field(gt=0, description="Odoo product.product ID")
    uom_id: int = Field(gt=0, description="Odoo uom.uom ID")
    quantity: int | float | str = Field(description="Positive quantity to order")
    unit_price: int | float | str = Field(description="Positive unit price")


class PurchaseOrderInput(BaseModel):
    vendor_id: int = Field(gt=0, description="Odoo res.partner vendor ID")
    company_id: int = Field(gt=0, description="Odoo res.company ID")
    currency_id: int = Field(gt=0, description="Odoo res.currency ID")
    lines: list[PurchaseOrderLine] = Field(min_length=1, max_length=50)
    date_planned: str | None = Field(default=None, description="Planned ISO date/datetime")
    warehouse_id: int | None = Field(default=None, gt=0, description="Optional warehouse ID")


def _json_type_to_annotation(prop_schema: dict[str, Any]) -> Any:
    enum_values = prop_schema.get("enum")
    if isinstance(enum_values, list) and enum_values:
        return Literal[tuple(enum_values)]  # type: ignore[valid-type]
    json_type = prop_schema.get("type")
    if json_type == "integer":
        return int
    if json_type == "number":
        return float
    if json_type == "boolean":
        return bool
    if json_type == "string":
        return str
    if json_type == "array":
        item_schema = prop_schema.get("items")
        if isinstance(item_schema, dict):
            return list.__class_getitem__(_json_type_to_annotation(item_schema))
        return list[dict[str, Any]]
    if json_type == "object":
        return dict[str, Any]
    return Any


def build_tool_signature(contract: ToolContract, *, include_approval_token: bool = False) -> inspect.Signature:
    """Derive a real typed Python signature directly from a ToolContract's input_schema."""
    props = contract.input_schema.get("properties", {})
    required = set(contract.input_schema.get("required", []))
    params: list[inspect.Parameter] = []

    if include_approval_token:
        params.append(
            inspect.Parameter(
                "approval_token",
                kind=inspect.Parameter.POSITIONAL_OR_KEYWORD,
                annotation=str,
            )
        )

    # Required params first, then optional params (Python signature rule)
    ordered_names = [name for name in props if name in required] + [name for name in props if name not in required]
    for name in ordered_names:
        prop_schema = props[name]
        base_type = _json_type_to_annotation(prop_schema)
        if name in required:
            params.append(
                inspect.Parameter(
                    name,
                    kind=inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    annotation=base_type,
                )
            )
        else:
            default = prop_schema.get("default", None)
            annotation = base_type if default is not None else base_type | None
            params.append(
                inspect.Parameter(
                    name,
                    kind=inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    default=default,
                    annotation=annotation,
                )
            )

    return inspect.Signature(parameters=params, return_annotation=dict[str, Any])
