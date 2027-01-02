"""Dynamic MCP connection manager and runtime tool discovery."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

import httpx2

from agent_erp.errors import DEFAULT_READ_RETRY, RetryPolicy, classify_error
from agent_erp.integrations.odoo.client import (
    OdooRateLimitError,
    OdooTimeoutError,
    OdooTransportError,
    OdooUnknownOutcomeError,
    OdooVerificationError,
)

from .client import AgentERPMCPClient


@dataclass(frozen=True)
class MCPConnection:
    name: str
    target: str | object
    enabled: bool = True
    auth_secret: str | None = None


@dataclass(frozen=True)
class DiscoveredTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    connection_name: str
    is_read_only: bool
    title: str = ""
    version: str = "1.0.0"

    @property
    def risk_level(self) -> str:
        return "read" if self.is_read_only else "write"

    @property
    def llm_input_schema(self) -> dict[str, Any]:
        """Return input schema with `approval_token` hidden from the LLM."""
        props = {k: v for k, v in self.input_schema.get("properties", {}).items() if k != "approval_token"}
        required = [k for k in self.input_schema.get("required", []) if k != "approval_token"]
        schema: dict[str, Any] = {"type": "object", "properties": props}
        if required:
            schema["required"] = required
        return schema


def _read_only_hint(tool: Any) -> bool:
    """Fail-safe: treat tools without explicit read-only annotation as approval-required writes."""
    annotations = getattr(tool, "annotations", None)
    if annotations is None:
        return False
    for attr in ("read_only_hint", "readOnlyHint"):
        value = getattr(annotations, attr, None)
        if isinstance(value, bool):
            return value
    if isinstance(annotations, dict):
        for key in ("read_only_hint", "readOnlyHint"):
            if isinstance(annotations.get(key), bool):
                return bool(annotations[key])
    return False


def _extract_schema(tool: Any) -> dict[str, Any]:
    raw = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
    if isinstance(raw, dict):
        return raw
    if hasattr(raw, "model_dump"):
        return dict(raw.model_dump())
    return {"type": "object", "properties": {}}


def _extract_error_text(content: Any) -> str:
    if isinstance(content, list):
        parts = [getattr(item, "text", None) or str(item) for item in content]
        return "\n".join(parts)
    return str(content or "MCP tool call failed.")


def _raise_structured_error(res: Any) -> None:
    raw_text = _extract_error_text(getattr(res, "content", None))
    start = raw_text.find("{")
    end = raw_text.rfind("}")
    if start != -1 and end > start:
        try:
            payload = json.loads(raw_text[start : end + 1])
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and ("error_type" in payload or "outcome" in payload):
            error_type = str(payload.get("error_type") or "")
            outcome = str(payload.get("outcome") or "")
            message = str(payload.get("message") or raw_text)
            if error_type in {"OdooTimeoutError", "TimeoutError"}:
                raise OdooTimeoutError(message)
            if error_type == "OdooRateLimitError":
                raise OdooRateLimitError(message)
            if error_type == "OdooVerificationError":
                raise OdooVerificationError(message)
            if outcome == "UNKNOWN" or error_type == "OdooUnknownOutcomeError":
                raise OdooUnknownOutcomeError(message)
            if error_type == "OdooTransportError":
                raise OdooTransportError(message)
            if error_type == "PermissionError":
                raise PermissionError(message)
            raise RuntimeError(message)
    raise RuntimeError(raw_text)


def _parse_call_result(res: Any) -> dict[str, Any]:
    if getattr(res, "is_error", False):
        _raise_structured_error(res)
    structured = getattr(res, "structured_content", None)
    if isinstance(structured, dict):
        return dict(structured)
    content = getattr(res, "content", None) or []
    for item in content:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {"text": text}
    return {"result": str(content)}


class MCPConnectionManager:
    """Manages MCP server connections, dynamic `list_tools()` discovery, and call routing."""

    def __init__(
        self,
        connections: list[MCPConnection] | None = None,
        *,
        timeout_seconds: float = 30.0,
        retry_policy: RetryPolicy = DEFAULT_READ_RETRY,
    ) -> None:
        self._connections: dict[str, MCPConnection] = {}
        self._timeout_seconds = timeout_seconds
        self._retry_policy = retry_policy
        self._tools: dict[str, DiscoveredTool] = {}
        self._status: dict[str, str] = {}
        for conn in connections or []:
            self.add_connection(conn.name, conn.target, enabled=conn.enabled, auth_secret=conn.auth_secret)

    def add_connection(
        self,
        name: str,
        target: str | object,
        *,
        enabled: bool = True,
        auth_secret: str | None = None,
    ) -> None:
        self._connections[name] = MCPConnection(name=name, target=target, enabled=enabled, auth_secret=auth_secret)
        self._status.setdefault(name, "configured")

    def remove_connection(self, name: str) -> None:
        self._connections.pop(name, None)
        self._status.pop(name, None)
        self._tools = {tname: tool for tname, tool in self._tools.items() if tool.connection_name != name}

    def list_connections(self) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        for tool in self._tools.values():
            counts[tool.connection_name] = counts.get(tool.connection_name, 0) + 1
        return [
            {
                "name": conn.name,
                "target": conn.target if isinstance(conn.target, str) else "<in-process>",
                "enabled": conn.enabled,
                "status": self._status.get(conn.name, "configured"),
                "tool_count": counts.get(conn.name, 0),
            }
            for conn in self._connections.values()
        ]

    async def adiscover_tools(self, *, force_refresh: bool = False) -> list[DiscoveredTool]:
        if self._tools and not force_refresh:
            return list(self._tools.values())

        discovered: dict[str, DiscoveredTool] = {}
        for conn in self._connections.values():
            if not conn.enabled:
                self._status[conn.name] = "disabled"
                continue
            client = AgentERPMCPClient(conn.target, timeout_seconds=self._timeout_seconds, auth_secret=conn.auth_secret)
            try:
                raw_tools = await client.list_tools()
                for tool in raw_tools:
                    name = str(tool.name)
                    discovered[name] = DiscoveredTool(
                        name=name,
                        description=str(getattr(tool, "description", "") or ""),
                        input_schema=_extract_schema(tool),
                        connection_name=conn.name,
                        is_read_only=_read_only_hint(tool),
                        title=str(getattr(tool, "title", "") or ""),
                    )
                self._status[conn.name] = "connected"
            except Exception as error:
                self._status[conn.name] = f"error: {type(error).__name__}"
                raise

        self._tools = discovered
        return list(self._tools.values())

    def discover_tools(self, *, force_refresh: bool = False) -> list[DiscoveredTool]:
        return asyncio.run(self.adiscover_tools(force_refresh=force_refresh))

    def get_available_tools(self) -> list[DiscoveredTool]:
        if not self._tools:
            return self.discover_tools(force_refresh=True)
        return list(self._tools.values())

    def get_tool(self, name: str) -> DiscoveredTool | None:
        if not self._tools:
            self.discover_tools(force_refresh=True)
        return self._tools.get(name)

    async def acall_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        approval_token: str | None = None,
    ) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None:
            await self.adiscover_tools(force_refresh=True)
            tool = self._tools.get(name)
        if tool is None:
            raise ValueError(f"Tool {name!r} was not discovered on any connected MCP server.")

        conn = self._connections[tool.connection_name]
        payload = dict(arguments)
        if approval_token is not None:
            payload["approval_token"] = approval_token

        is_write = (approval_token is not None) or (not tool.is_read_only)
        max_attempts = 1 if is_write else max(1, self._retry_policy.max_attempts)
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            client = AgentERPMCPClient(conn.target, timeout_seconds=self._timeout_seconds, auth_secret=conn.auth_secret)
            try:
                result = await client.call_tool(name, payload)
                return _parse_call_result(result)
            except (TimeoutError, ConnectionError, httpx2.TimeoutException, httpx2.TransportError) as error:
                if is_write:
                    raise OdooUnknownOutcomeError(
                        f"MCP transport failed during write {name!r} ({type(error).__name__}); outcome unknown."
                    ) from error
                last_error = error
                info = classify_error(error, is_write=False)
                if not self._retry_policy.should_retry(info, attempt=attempt, is_write=False):
                    raise
                await asyncio.sleep(self._retry_policy.delay_for(attempt))
            except (OdooRateLimitError, OdooTimeoutError, OdooTransportError) as error:
                if is_write:
                    raise
                last_error = error
                info = classify_error(error, is_write=False)
                if not self._retry_policy.should_retry(info, attempt=attempt, is_write=False):
                    raise
                await asyncio.sleep(self._retry_policy.delay_for(attempt))
        assert last_error is not None
        raise last_error

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        approval_token: str | None = None,
    ) -> dict[str, Any]:
        return asyncio.run(self.acall_tool(name, arguments, approval_token=approval_token))
