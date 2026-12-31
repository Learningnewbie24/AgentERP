"""Sleek, zero-dependency terminal UI helpers for the AgentERP CLI."""

from __future__ import annotations

import json
import os
import sys
import textwrap
from typing import Any

from agent_erp.agent.prompting import strip_control_chars


def _supports_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def _safe(text: Any) -> str:
    """Sanitize untrusted ERP text so ANSI escapes or control chars cannot alter the terminal."""
    return strip_control_chars(str(text))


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
        f" Model    : {_safe(model)}",
        f" Odoo     : {_safe(odoo_url)}",
        f" Tools    : {tool_count} explicit tools across {domain_count} domains ({_safe(mode)})",
        f" Session  : {_safe(session_id)}",
        " Commands : /help  /tools  /sessions  /status  /exit",
    ]
    for row in rows:
        print(THEME.cyan("│") + row[:width].ljust(width) + THEME.cyan("│"))
    print(THEME.cyan(f"└{line}┘"))


def print_step(kind: str, text: str, *, debug: bool = False) -> None:
    clean = _safe(text)
    if kind == "thinking":
        if debug:
            print(THEME.dim(f"  · {clean}"))
        return
    if kind == "tool_start":
        print(THEME.dim(f"  ⚙ {clean}"))
    elif kind == "tool_done":
        print(THEME.green(f"  ✓ {clean}"))
    elif kind == "tool_error":
        print(THEME.red(f"  ✗ {clean}"))
    elif kind == "warn":
        print(THEME.yellow(f"  ! {clean}"))


def _wrap_card_line(text: str, width: int) -> list[str]:
    safe = _safe(text)
    paragraphs = safe.split("\n")
    out: list[str] = []
    for para in paragraphs:
        if not para:
            out.append("")
            continue
        out.extend(textwrap.wrap(para, width=width, break_long_words=True, break_on_hyphens=False) or [""])
    return out


def _friendly_rows(
    arguments: dict[str, Any],
    *,
    resolved_names: dict[str, str] | None = None,
    previous_values: dict[str, Any] | None = None,
    provenance: dict[str, str] | None = None,
) -> list[tuple[str, str, str]]:
    """Build (label, formatted_value, provenance_note) rows — never drops or truncates any argument."""
    names = resolved_names or {}
    prev = previous_values or {}
    prov = provenance or {}
    rows: list[tuple[str, str, str]] = []
    computed_total = 0.0
    has_total = False

    for key, value in arguments.items():
        if key == "approval_token":
            continue
        label = _safe(key.replace("_", " ").capitalize())
        source = prov.get(key, "")
        note = "" if not source or source == "user message" else f"[{_safe(source)}]"

        if key in {"lines", "moves"} and isinstance(value, list):
            for idx, item in enumerate(value, start=1):
                if isinstance(item, dict):
                    parts = []
                    qty = item.get("quantity", item.get("product_qty"))
                    price = item.get("unit_price", item.get("price_unit"))
                    if item.get("product_id") is not None:
                        pid_label = f"product #{_safe(item['product_id'])}"
                        line_prod_name = names.get(f"{key}[{idx - 1}].product_id")
                        if line_prod_name:
                            pid_label = f"{pid_label} ({_safe(line_prod_name)})"
                        parts.append(pid_label)
                    elif item.get("name"):
                        parts.append(_safe(item["name"]))
                    if qty is not None:
                        parts.append(f"qty {_safe(qty)}")
                    if price is not None:
                        parts.append(f"@ {_safe(price)}")
                    try:
                        if qty is not None and price is not None:
                            computed_total += float(qty) * float(price)
                            has_total = True
                    except (TypeError, ValueError):
                        pass
                    line_sources = {
                        prov.get(f"{key}[{idx - 1}].{k}", "")
                        for k in item
                        if prov.get(f"{key}[{idx - 1}].{k}", "") not in {"", "user message"}
                    }
                    line_note = f"[{', '.join(sorted(_safe(s) for s in line_sources))}]" if line_sources else ""
                    rows.append((f"Line {idx}", ", ".join(parts) or _safe(json.dumps(item)), line_note))
                else:
                    rows.append((f"Line {idx}", _safe(item), ""))
            continue

        if isinstance(value, bool):
            formatted = "Yes" if value else "No"
        elif isinstance(value, (dict, list)):
            formatted = _safe(json.dumps(value, ensure_ascii=False))
        elif value == "":
            formatted = "(empty)"
        else:
            formatted = _safe(value)
            if key in names:
                formatted = f"{formatted} ({_safe(names[key])})"

        if key in prev and prev[key] != value:
            raw_old = prev[key][1] if isinstance(prev[key], list) and len(prev[key]) >= 2 else prev[key]
            old_val = "(empty)" if raw_old in (False, None, "") else _safe(raw_old)
            formatted = f"{old_val} -> {formatted}"

        rows.append((label, formatted, note))

    if has_total:
        rows.append(("Estimated total", f"{computed_total:,.2f}", ""))
    return rows


def print_approval_card(execution_id: str, approval: dict[str, Any]) -> None:
    width = 66
    inner = width - 2
    border = "─" * width
    tool_name = _safe(approval.get("tool_name", ""))
    pretty_title = tool_name.replace("_", " ").capitalize()
    arguments = approval.get("arguments", {}) or {}
    preconditions = approval.get("preconditions", {}) or {}
    warnings = [w for w in (preconditions.get("warnings") or []) if w]
    rows = _friendly_rows(
        arguments,
        resolved_names=preconditions.get("resolved_names"),
        previous_values=preconditions.get("previous_values"),
        provenance=preconditions.get("provenance"),
    )
    label_width = min(20, max((len(k) for k, _, _ in rows), default=12))

    def emit_wrapped(text: str, *, style: str = "") -> None:
        for chunk in _wrap_card_line(text, inner):
            padded = f" {chunk}".ljust(width)
            if style == "bold":
                print(THEME.yellow("│") + THEME.bold(padded) + THEME.yellow("│"))
            elif style == "red":
                print(THEME.yellow("│") + THEME.red(padded) + THEME.yellow("│"))
            elif style == "dim":
                print(THEME.yellow("│") + THEME.dim(padded) + THEME.yellow("│"))
            else:
                print(THEME.yellow("│") + padded + THEME.yellow("│"))

    print()
    print(THEME.yellow(f"┌{border}┐"))
    emit_wrapped(f"APPROVAL REQUIRED — {pretty_title}", style="bold")
    print(THEME.yellow(f"├{border}┤"))
    emit_wrapped(f"Tool      : {tool_name}")
    emit_wrapped(f"Execution : {_safe(execution_id)}")
    emit_wrapped(f"Approval  : {_safe(approval.get('approval_id', ''))}")

    if warnings:
        print(THEME.yellow(f"├{border}┤"))
        emit_wrapped("WARNING: suspicious text detected in retrieved data:", style="red")
        for warn in warnings:
            emit_wrapped(f"- {warn}", style="red")

    if rows:
        print(THEME.yellow(f"├{border}┤"))
        emit_wrapped(f"{'Field'.ljust(label_width)} | Proposed value", style="bold")
        for label, value, note in rows:
            # Never truncate: wrap long values cleanly across continuation lines.
            prefix = f"{label.ljust(label_width)} | "
            avail = max(16, inner - len(prefix))
            chunks = _wrap_card_line(value, avail)
            emit_wrapped(f"{prefix}{chunks[0]}")
            for cont in chunks[1:]:
                emit_wrapped(f"{' ' * len(prefix)}{cont}")
            if note:
                highlight = "red" if "not found" in note.lower() else "dim"
                emit_wrapped(f"{' ' * len(prefix)}{note}", style=highlight)

    print(THEME.yellow(f"├{border}┤"))
    emit_wrapped("Draft / safe write only — will not confirm, post, or send.", style="dim")
    print(THEME.yellow(f"└{border}┘"))


def _format_cell(value: Any, max_len: int = 28) -> str:
    if isinstance(value, list):
        text = str(value[1]) if len(value) >= 2 else str(value[0]) if value else ""
    elif value is False or value is None:
        text = "—"
    else:
        text = str(value)
    text = _safe(text).replace("\n", " ").strip()
    return text if len(text) <= max_len else text[: max_len - 1] + "…"


def render_observation_table(observations: list[dict[str, Any]], max_rows: int = 12) -> str:
    """Render clean aligned tables for Odoo list results with control characters stripped."""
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
        widths = {c: max(len(_safe(c)), max(len(_format_cell(r.get(c))) for r in rows)) for c in cols}
        header = " | ".join(_safe(c).ljust(widths[c]) for c in cols)
        sep = "-+-".join("-" * widths[c] for c in cols)
        lines = [header, sep]
        for row in rows:
            lines.append(" | ".join(_format_cell(row.get(c)).ljust(widths[c]) for c in cols))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
