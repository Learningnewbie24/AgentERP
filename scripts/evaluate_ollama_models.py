"""Run a small Phase 0 Ollama tool-selection and latency evaluation."""

from __future__ import annotations

import json
import time

from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langchain_ollama import ChatOllama


@tool
def search_sales_orders(customer: str = "", limit: int = 10) -> str:
    """Search sales orders, optionally for a customer name."""
    return json.dumps({"customer": customer, "limit": limit})


@tool
def count_open_invoices(customer: str = "") -> str:
    """Count open customer invoices, optionally for a customer name."""
    return json.dumps({"customer": customer})


PROMPTS = (
    ("Find the latest sales orders for Acme", "search_sales_orders"),
    ("How many open invoices does Fabrikam have?", "count_open_invoices"),
)


def main() -> int:
    models = ("qwen3.5:4b", "nemotron-3.5-bolt:e4b")
    tools = [search_sales_orders, count_open_invoices]

    for model_name in models:
        correct = 0
        latencies: list[int] = []
        print(f"MODEL={model_name}")
        model = ChatOllama(model=model_name, base_url="http://localhost:11434", temperature=0)
        bound = model.bind_tools(tools)

        for prompt, expected_tool in PROMPTS:
            started = time.perf_counter()
            try:
                response = bound.invoke([HumanMessage(content=prompt)])
                elapsed = int((time.perf_counter() - started) * 1000)
                latencies.append(elapsed)
                tool_calls = getattr(response, "tool_calls", [])
                chosen = tool_calls[0]["name"] if tool_calls else "none"
                argument_valid = bool(tool_calls) and isinstance(tool_calls[0].get("args"), dict)
                if chosen == expected_tool:
                    correct += 1
                print(f"PROMPT={prompt!r} CHOSEN={chosen} ARGS_VALID={argument_valid} LATENCY_MS={elapsed}")
            except Exception as error:
                elapsed = int((time.perf_counter() - started) * 1000)
                latencies.append(elapsed)
                print(f"PROMPT={prompt!r} CHOSEN=error ERROR={type(error).__name__} LATENCY_MS={elapsed}")

        average_latency = sum(latencies) // len(latencies) if latencies else 0
        print(
            f"MODEL_SUMMARY model={model_name} tool_accuracy={correct}/{len(PROMPTS)} "
            f"average_latency_ms={average_latency}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
