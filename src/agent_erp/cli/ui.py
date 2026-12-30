"""Sleek, zero-dependency terminal UI helpers for the AgentERP CLI."""

from __future__ import annotations

import json
import os
import sys
from typing import Any


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


class Theme:
    def __init__(self, enabled: bool | None = None) -> None:
        self.enabled = _supports_color() if enabled is None else enabled

    def _wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)


THEME = Theme()


def print_banner(
    *,
    model: str,
    odoo_url: str,
    tool_count: int,
    domain_count: int,
    mode: str,
    session_id: str,
) -> None:
    width = 64
    line = "─" * width
    print(THEME.cyan(f"┌{line}┐"))
    title = " AgentERP · Odoo 20 Autonomous Assistant"
    print(THEME.cyan("│") + THEME.bold(title.ljust(width)) + THEME.cyan("│"))
    rows = [
        f" Model    : {model}",
        f" Odoo     : {odoo_url}",
        f" Tools    : {tool_count} explicit tools across {domain_count} domains ({mode})",
        f" Session  : {session_id}",
        " Commands : /help  /tools  /sessions  /status  /exit",
    ]
    for row in rows:
        print(THEME.cyan("│") + row[:width].ljust(width) + THEME.cyan("│"))
    print(THEME.cyan(f"└{line}┘"))


def print_step(kind: str, text: str, *, debug: bool = False) -> None:
    if kind == "thinking":
        if debug:
            print(THEME.dim(f"  · {text}"))
        return
    if kind == "tool_start":
        print(THEME.dim(f"  ⚙ {text}"))
    elif kind == "tool_done":
        print(THEME.green(f"  ✓ {text}"))
    elif kind == "tool_error":
        print(THEME.red(f"  ✗ {text}"))
    elif kind == "warn":
        print(THEME.yellow(f"  ! {text}"))


def _friendly_rows(arguments: dict[str, Any]) -> list[tuple[str, str]]:
    """Convert raw write arguments into readable Field / Proposed Value rows."""
    rows: list[tuple[str, str]] = []
    computed_total = 0.0
    has_total = False

    for key, value in arguments.items():
        if key == "approval_token":
            continue
        label = key.replace("_", " ").capitalize()
        if key in {"lines", "moves"} and isinstance(value, list):
            for idx, item in enumerate(value, start=1):
                if isinstance(item, dict):
                    parts = []
                    qty = item.get("quantity", item.get("product_qty"))
                    price = item.get("unit_price", item.get("price_unit"))
                    if item.get("product_id") is not None:
                        parts.append(f"product #{item['product_id']}")
                    elif item.get("name"):
                        parts.append(str(item["name"]))
                    if qty is not None:
                        parts.append(f"qty {qty}")
                    if price is not None:
                        parts.append(f"@ {price}")
                    try:
                        if qty is not None and price is not None:
                            computed_total += float(qty) * float(price)
                            has_total = True
                    except (TypeError, ValueError):
                        pass
                    rows.append((f"Line {idx}", ", ".join(parts) or json.dumps(item)))
                else:
                    rows.append((f"Line {idx}", str(item)))
        elif isinstance(value, bool):
            rows.append((label, "Yes" if value else "No"))
        elif isinstance(value, (dict, list)):
            rows.append((label, json.dumps(value, ensure_ascii=False)))
        else:
            rows.append((label, str(value)))

    if has_total:
        rows.append(("Estimated total", f"{computed_total:,.2f}"))
    return rows


def print_approval_card(execution_id: str, approval: dict[str, Any]) -> None:
    width = 66
    border = "─" * width
    tool_name = str(approval.get("tool_name", ""))
    pretty_title = tool_name.replace("_", " ").capitalize()
    arguments = approval.get("arguments", {}) or {}
    rows = _friendly_rows(arguments)
    label_width = min(20, max((len(k) for k, _ in rows), default=12))

    print()
    print(THEME.yellow(f"┌{border}┐"))
    print(
        THEME.yellow("│")
        + THEME.bold(f" ⚠  APPROVAL REQUIRED — {pretty_title}"[:width].ljust(width))
        + THEME.yellow("│")
    )
    print(THEME.yellow(f"├{border}┤"))
    print(THEME.yellow("│") + f" Tool       : {tool_name}"[:width].ljust(width) + THEME.yellow("│"))
    print(THEME.yellow("│") + f" Execution  : {execution_id}"[:width].ljust(width) + THEME.yellow("│"))
    print(
        THEME.yellow("│") + f" Approval   : {approval.get('approval_id', '')}"[:width].ljust(width) + THEME.yellow("│")
    )
    if rows:
        print(THEME.yellow(f"├{border}┤"))
        header = f" {'Field'.ljust(label_width)} | Proposed value"
        print(THEME.yellow("│") + THEME.bold(header[:width].ljust(width)) + THEME.yellow("│"))
        for label, value in rows[:20]:
            line = f" {label.ljust(label_width)} | {value}"
            print(THEME.yellow("│") + line[:width].ljust(width) + THEME.yellow("│"))
    print(THEME.yellow(f"├{border}┤"))
    note = " Draft / safe write only — will not confirm, post, or send."
    print(THEME.yellow("│") + THEME.dim(note[:width].ljust(width)) + THEME.yellow("│"))
    print(THEME.yellow(f"└{border}┘"))


def _format_cell(value: Any, max_len: int = 28) -> str:
    if isinstance(value, list):
        text = str(value[1]) if len(value) >= 2 else str(value[0]) if value else ""
    elif value is False or value is None:
        text = "—"
    else:
        text = str(value)
    text = text.replace("\n", " ").strip()
    return text if len(text) <= max_len else text[: max_len - 1] + "…"


def render_observation_table(observations: list[dict[str, Any]], max_rows: int = 12) -> str:
    """Render clean aligned tables for Odoo list results when present."""
    blocks: list[str] = []
    for obs in observations:
        result = obs.get("result")
        if not isinstance(result, dict):
            continue
        rows: list[dict[str, Any]] | None = None
        for key, value in result.items():
            if key == "tool":
                continue
            if isinstance(value, list) and value and isinstance(value[0], dict):
                rows = value[:max_rows]
                break
        if not rows:
            continue

        preferred = [
            "id",
            "name",
            "partner_name",
            "default_code",
            "partner_id",
            "state",
            "qty_available",
            "virtual_available",
            "amount_total",
            "email",
            "work_email",
            "job_title",
            "start",
            "date",
        ]
        cols = [c for c in preferred if c in rows[0]][:6]
        if not cols:
            cols = list(rows[0].keys())[:5]
        widths = {c: max(len(c), max(len(_format_cell(r.get(c))) for r in rows)) for c in cols}
        header = " | ".join(c.ljust(widths[c]) for c in cols)
        sep = "-+-".join("-" * widths[c] for c in cols)
        lines = [header, sep]
        for row in rows:
            lines.append(" | ".join(_format_cell(row.get(c)).ljust(widths[c]) for c in cols))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
