"""Convert dynamically discovered MCP tools into LangChain StructuredTools and filter by relevance."""

from __future__ import annotations

import re
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import Field, create_model

from .manager import DiscoveredTool, MCPConnectionManager

_SYNONYMS: dict[str, tuple[str, ...]] = {
    "inven": ("inventory", "product", "stock", "warehouse"),
    "item": ("product", "inventory", "stock"),
    "items": ("product", "inventory", "stock"),
    "stock": ("product", "quant", "warehouse", "low_stock", "inventory"),
    "sku": ("product", "default_code"),
    "po": ("purchase", "vendor", "order"),
    "pos": ("purchase", "vendor", "order"),
    "reorder": ("low_stock", "purchase", "vendor"),
    "supplier": ("vendor", "purchase"),
    "so": ("sales", "order", "quotation"),
    "quote": ("sales", "quotation"),
    "quotes": ("sales", "quotation"),
    "bill": ("vendor_bill", "invoice", "invoicing"),
    "bills": ("vendor_bill", "invoice", "invoicing"),
    "pay": ("payment", "invoicing"),
    "staff": ("employee", "hr", "department"),
    "worker": ("employee", "hr"),
    "developer": ("employee", "job", "hr"),
    "user": ("users", "user", "employee"),
    "users": ("users", "user", "employee"),
    "hire": ("recruitment", "applicant", "job"),
    "hiring": ("recruitment", "applicant", "job"),
    "candidate": ("applicant", "recruitment"),
    "meeting": ("calendar", "event"),
    "schedule": ("calendar", "event"),
    "customer": ("contact", "partner", "sales", "invoice"),
    "company": ("contact", "partner"),
    "bom": ("manufacturing", "material"),
    "mo": ("manufacturing", "production"),
    "receipt": ("expense", "expenses"),
}

_STOPWORDS = {
    "the",
    "all",
    "for",
    "and",
    "with",
    "from",
    "that",
    "this",
    "what",
    "show",
    "list",
    "get",
    "find",
    "please",
    "can",
    "you",
    "are",
    "how",
    "many",
    "into",
    "about",
    "our",
    "have",
    "need",
    "create",
    "update",
    "search",
    "draft",
    "new",
    "edit",
    "add",
    "make",
    "change",
    "check",
    "want",
    "just",
    "his",
    "her",
    "him",
    "yes",
    "yeah",
    "ok",
    "okay",
    "sure",
    "record",
    "records",
    "name",
    "named",
}


def _tokens(text: str) -> set[str]:
    raw = re.findall(r"[a-z0-9_]+", (text or "").lower())
    expanded: set[str] = set()
    for word in raw:
        if len(word) < 2 or word in _STOPWORDS:
            continue
        expanded.add(word)
        if len(word) > 3 and word.endswith("s"):
            expanded.add(word[:-1])
        expanded.update(_SYNONYMS.get(word, ()))
    return expanded


_WRITE_INTENT_WORDS = {
    "create",
    "add",
    "new",
    "make",
    "update",
    "edit",
    "change",
    "schedule",
    "log",
    "prepare",
    "draft",
}


def filter_relevant_tools(
    tools: list[DiscoveredTool],
    user_request: str,
    *,
    history_text: str = "",
    tool_hints: list[str] | tuple[str, ...] = (),
    domains: list[str] | tuple[str, ...] = (),
    max_tools: int = 24,
) -> list[DiscoveredTool]:
    """Rank discovered MCP tools by overlap with request, planned tool hints, domains, and history."""
    if len(tools) <= max_tools:
        return list(tools)

    hint_set = set(tool_hints)
    domain_set = set(domains)
    req_tokens = _tokens(user_request)
    hist_tokens = _tokens(history_text)
    if not req_tokens and not hist_tokens and not hint_set and not domain_set:
        # Broad/empty prompt: show primary search tools first
        reads = [t for t in tools if t.is_read_only]
        return reads[:max_tools]

    combined_words = set(re.findall(r"[a-z]+", f"{user_request} {history_text}".lower()))
    wants_write = bool(combined_words & _WRITE_INTENT_WORDS)

    scored: list[tuple[int, int, DiscoveredTool]] = []
    for idx, tool in enumerate(tools):
        haystack = f"{tool.name.replace('_', ' ')} {tool.title} {tool.description}".lower()
        name_tokens = _tokens(tool.name.replace("_", " "))
        desc_tokens = _tokens(haystack)

        score = 0
        if tool.name in hint_set:
            score += 50
        for dom in domain_set:
            if f"[{dom}]" in tool.description.lower() or tool.title.lower().startswith(f"{dom}:"):
                score += 8
        for tok in req_tokens:
            if tok in name_tokens:
                score += 6
            elif tok in haystack:
                score += 3
            elif tok in desc_tokens:
                score += 2
        for tok in hist_tokens:
            if tok in name_tokens:
                score += 2
            elif tok in haystack:
                score += 1

        if score > 0:
            if wants_write and not tool.is_read_only:
                score += 2
            elif not wants_write and tool.is_read_only:
                score += 1
            scored.append((score, -idx, tool))

    if not scored:
        reads = [t for t in tools if t.is_read_only]
        return reads[:max_tools]

    scored.sort(reverse=True)
    return [item[2] for item in scored[:max_tools]]


def _schema_to_pydantic_args(tool_name: str, input_schema: dict[str, Any]) -> type:
    props = input_schema.get("properties", {})
    required = set(input_schema.get("required", []))
    fields: dict[str, Any] = {}
    type_map: dict[str, Any] = {
        "integer": int,
        "number": float,
        "boolean": bool,
        "string": str,
        "array": list[Any],
        "object": dict[str, Any],
    }
    for name, spec in props.items():
        if name == "approval_token":
            continue
        py_type = type_map.get(str(spec.get("type", "")), Any)
        desc = str(spec.get("description", ""))
        if name in required:
            fields[name] = (py_type, Field(..., description=desc))
        else:
            default = spec.get("default", None)
            fields[name] = (py_type | None, Field(default=default, description=desc))
    return create_model(f"{tool_name}_Args", **fields)


class MCPToolAdapter:
    """Converts discovered MCP tool definitions into LangChain StructuredTools."""

    def __init__(self, manager: MCPConnectionManager) -> None:
        self.manager = manager

    def convert(self, mcp_tool: DiscoveredTool, *, approval_token: str | None = None) -> StructuredTool:
        args_model = _schema_to_pydantic_args(mcp_tool.name, mcp_tool.llm_input_schema)

        def _invoke(**kwargs: Any) -> dict[str, Any]:
            cleaned = {k: v for k, v in kwargs.items() if v is not None}
            return self.manager.call_tool(mcp_tool.name, cleaned, approval_token=approval_token)

        return StructuredTool(
            name=mcp_tool.name,
            description=mcp_tool.description or mcp_tool.name,
            args_schema=args_model,
            func=_invoke,
        )

    def build_agent_tools(
        self,
        user_request: str,
        *,
        history_text: str = "",
        max_tools: int = 16,
    ) -> list[StructuredTool]:
        discovered = self.manager.get_available_tools()
        relevant = filter_relevant_tools(discovered, user_request, history_text=history_text, max_tools=max_tools)
        return [self.convert(tool) for tool in relevant]
