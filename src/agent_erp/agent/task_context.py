"""Structured task context and completion evaluation for multi-step AgentERP workflows."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from agent_erp.errors import ErrorInfo

_SKIP_RESULT_KEYS = frozenset({"tool", "status", "operation_key", "ok", "meta", "error"})


@dataclass
class PlanStep:
    id: str
    description: str
    tool_hint: str = ""
    status: str = "pending"  # "pending" | "in_progress" | "done" | "failed" | "skipped"
    depends_on: list[str] = field(default_factory=list)
    result_summary: str = ""


@dataclass
class TaskEvaluation:
    status: str  # "complete" | "in_progress" | "awaiting_approval" | "needs_info" | "blocked"
    completed_steps: int
    total_steps: int
    has_more: bool = False
    missing_info: list[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskContext:
    goal: str
    intent: str
    domains: list[str] = field(default_factory=list)
    steps: list[PlanStep] = field(default_factory=list)
    facts: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    has_more: bool = False

    def tool_hints(self) -> list[str]:
        return [step.tool_hint for step in self.steps if step.tool_hint]

    def active_step(self) -> PlanStep | None:
        for step in self.steps:
            if step.status in {"pending", "in_progress"}:
                return step
        return None

    def mark_tool_success(self, tool_name: str, result: dict[str, Any]) -> None:
        count: int | None = None
        ids: list[int] = []
        for key, value in result.items():
            if key in _SKIP_RESULT_KEYS:
                continue
            if isinstance(value, list):
                count = len(value)
                ids = [item["id"] for item in value[:5] if isinstance(item, dict) and isinstance(item.get("id"), int)]
                break
            if isinstance(value, dict) and isinstance(value.get("id"), int):
                count = 1
                ids = [value["id"]]
                break

        meta = result.get("meta")
        has_more = bool(meta.get("has_more")) if isinstance(meta, dict) else False
        if has_more:
            self.has_more = True

        summary = f"{count} record(s)" if count is not None else str(result.get("status", "ok"))
        if ids:
            summary += f" (ids: {', '.join(str(i) for i in ids)})"
        if has_more:
            summary += " [more pages available]"

        self.facts.append({"tool": tool_name, "summary": summary, "count": count, "ids": ids, "has_more": has_more})

        matched = False
        for step in self.steps:
            if step.status in {"pending", "in_progress"} and step.tool_hint == tool_name:
                step.status = "done"
                step.result_summary = summary
                matched = True
                break
        if not matched:
            self.steps.append(
                PlanStep(
                    id=f"s{len(self.steps) + 1}",
                    description=f"Run {tool_name}",
                    tool_hint=tool_name,
                    status="done",
                    result_summary=summary,
                )
            )

    def mark_tool_error(self, tool_name: str, info: ErrorInfo) -> None:
        self.errors.append({"tool": tool_name, **info.to_dict()})
        for step in self.steps:
            if step.status in {"pending", "in_progress"} and step.tool_hint == tool_name:
                step.status = "failed"
                step.result_summary = f"{info.code}: {info.message[:120]}"
                return
        self.steps.append(
            PlanStep(
                id=f"s{len(self.steps) + 1}",
                description=f"Run {tool_name}",
                tool_hint=tool_name,
                status="failed",
                result_summary=f"{info.code}: {info.message[:120]}",
            )
        )

    def mark_awaiting_approval(self, tool_name: str) -> None:
        for step in self.steps:
            if step.status in {"pending", "in_progress"} and step.tool_hint == tool_name:
                step.status = "in_progress"
                step.result_summary = "awaiting human approval"
                return
        self.steps.append(
            PlanStep(
                id=f"s{len(self.steps) + 1}",
                description=f"Prepare approval for {tool_name}",
                tool_hint=tool_name,
                status="in_progress",
                result_summary="awaiting human approval",
            )
        )

    def evaluate(
        self,
        *,
        awaiting_approval: bool = False,
        blocked: bool = False,
        needs_info: bool = False,
        missing_info: list[str] | None = None,
        final_reply: bool = False,
    ) -> TaskEvaluation:
        total = len(self.steps)
        completed = sum(1 for step in self.steps if step.status == "done")
        failed = [step for step in self.steps if step.status == "failed"]
        pending = [step for step in self.steps if step.status in {"pending", "in_progress"}]

        if blocked:
            return TaskEvaluation("blocked", completed, total, self.has_more, [], "Blocked by policy.")
        if awaiting_approval:
            return TaskEvaluation(
                "awaiting_approval",
                completed,
                total,
                self.has_more,
                [],
                "Paused for human approval before executing write.",
            )
        if needs_info:
            return TaskEvaluation(
                "needs_info",
                completed,
                total,
                self.has_more,
                list(missing_info or []),
                "Waiting for required details from the user.",
            )
        if failed and completed == 0:
            return TaskEvaluation(
                "blocked",
                completed,
                total,
                self.has_more,
                [],
                f"Step failed: {failed[0].result_summary or failed[0].description}",
            )
        if pending and not final_reply:
            return TaskEvaluation(
                "in_progress",
                completed,
                total,
                self.has_more,
                [],
                f"Next step: {pending[0].description}",
            )
        if failed:
            return TaskEvaluation(
                "complete",
                completed,
                total,
                self.has_more,
                [],
                f"Completed with {len(failed)} failed step(s): {failed[0].description}",
            )
        reason = "All planned steps completed." if total else "Direct reply completed."
        if self.has_more:
            reason += " Additional pages are available via offset."
        return TaskEvaluation("complete", completed, total, self.has_more, [], reason)

    def to_prompt_summary(self) -> str:
        lines = [
            f"Intent: {self.intent}",
            f"Domains: {', '.join(self.domains) if self.domains else 'general'}",
        ]
        if self.steps:
            lines.append("Plan:")
            for step in self.steps:
                hint = f" ({step.tool_hint})" if step.tool_hint else ""
                note = f" -> {step.result_summary}" if step.result_summary else ""
                lines.append(f"  - [{step.status}] {step.id}: {step.description}{hint}{note}")
        if self.facts:
            lines.append("Gathered facts:")
            for fact in self.facts[-6:]:
                lines.append(f"  - {fact['tool']}: {fact['summary']}")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "intent": self.intent,
            "domains": list(self.domains),
            "has_more": self.has_more,
            "steps": [asdict(step) for step in self.steps],
            "facts": list(self.facts),
            "errors": list(self.errors),
        }
