"""Standalone MCP client for AgentERP tool listing and invocation."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx2
from mcp import Client


def _build_bearer_auth(secret: str | None) -> httpx2.Auth | None:
    if not secret:
        return None

    def _attach(request: httpx2.Request) -> httpx2.Request:
        request.headers["Authorization"] = f"Bearer {secret}"
        return request

    return httpx2.FunctionAuth(_attach)


class AgentERPMCPClient:
    def __init__(
        self,
        target: str | object,
        timeout_seconds: float = 30.0,
        *,
        auth_secret: str | None = None,
    ) -> None:
        self.target = target
        self.timeout_seconds = timeout_seconds
        self.auth_secret = auth_secret

    def _client_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"read_timeout_seconds": self.timeout_seconds}
        if isinstance(self.target, str) and self.auth_secret:
            kwargs["auth"] = _build_bearer_auth(self.auth_secret)
        return kwargs

    async def list_tools(self) -> list[Any]:
        async with Client(self.target, **self._client_kwargs()) as client:
            result = await client.list_tools()
            return list(result.tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
    ) -> Any:
        async with Client(self.target, **self._client_kwargs()) as client:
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

    client = AgentERPMCPClient(args.target, auth_secret=config.mcp_auth_secret() or None)

    async def run() -> int:
        tools = await client.list_tools()
        print("\n".join(tool.name for tool in tools))
        return 0

    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
