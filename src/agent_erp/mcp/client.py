"""Standalone MCP client for AgentERP tool listing and invocation."""

from __future__ import annotations

import asyncio
from typing import Any

from mcp import Client


class AgentERPMCPClient:
    def __init__(self, target: str | object, timeout_seconds: float = 30.0) -> None:
        self.target = target
        self.timeout_seconds = timeout_seconds

    async def list_tools(self) -> list[Any]:
        async with Client(self.target, read_timeout_seconds=self.timeout_seconds) as client:
            result = await client.list_tools()
            return list(result.tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> Any:
        async with Client(self.target, read_timeout_seconds=self.timeout_seconds) as client:
            return await client.call_tool(
                name,
                arguments,
                read_timeout_seconds=self.timeout_seconds,
            )


def main() -> int:
    import argparse

    from agent_erp import config

    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default=config.mcp_url())
    args = parser.parse_args()

    client = AgentERPMCPClient(args.target)

    async def run() -> int:
        tools = await client.list_tools()
        print("\n".join(tool.name for tool in tools))
        return 0

    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
