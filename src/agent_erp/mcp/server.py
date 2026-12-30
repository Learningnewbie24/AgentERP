"""Streamable HTTP MCP server exposing all registered AgentERP read and write tools."""

from __future__ import annotations

import logging
from typing import Any

from mcp.server import MCPServer

from agent_erp.integrations.odoo.client import OdooClient
from agent_erp.integrations.odoo.purchase import create_draft_purchase_order, validate_draft_purchase_arguments
from agent_erp.security.approval_context import TOOL_VERSION, validate_approval_token
from agent_erp.tools.executor import WRITE_HANDLERS, execute_tool
from agent_erp.tools.registry import TOOL_REGISTRY

LOGGER = logging.getLogger("agent-erp.mcp")


def _register_read_tool(server: MCPServer, odoo_client: OdooClient, catalog: dict[str, Any] | None, name: str) -> None:
    contract = TOOL_REGISTRY[name]

    def read_wrapper(arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            result = execute_tool(odoo_client, name, arguments or {}, catalog=catalog)
            LOGGER.info("MCP read completed tool=%s", name)
            return result
        except Exception as error:
            LOGGER.error("MCP read failed tool=%s error=%s", name, type(error).__name__)
            raise RuntimeError(str(error)) from error

    read_wrapper.__name__ = name
    read_wrapper.__doc__ = contract.description
    server.tool(name=name, description=contract.description)(read_wrapper)


def _register_generic_write_tool(
    server: MCPServer,
    odoo_client: OdooClient,
    signing_key: str,
    name: str,
) -> None:
    contract = TOOL_REGISTRY[name]

    def write_wrapper(approval_token: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            result = execute_tool(
                odoo_client,
                name,
                arguments,
                signing_key=signing_key,
                approval_token=approval_token,
            )
            LOGGER.info("MCP write completed tool=%s status=%s", name, result.get("status"))
            return result
        except PermissionError as error:
            LOGGER.warning("MCP write rejected tool=%s: approval validation failed", name)
            raise PermissionError(str(error)) from error
        except Exception as error:
            LOGGER.error("MCP write failed tool=%s error=%s", name, type(error).__name__)
            raise RuntimeError(str(error)) from error

    write_wrapper.__name__ = name
    write_wrapper.__doc__ = contract.description
    server.tool(name=name, description=contract.description)(write_wrapper)


def build_mcp_server(
    odoo_client: OdooClient,
    signing_key: str,
    *,
    catalog: dict[str, Any] | None = None,
    include_all_tools: bool = True,
) -> MCPServer:
    server = MCPServer(
        "AgentERP",
        version=TOOL_VERSION,
        instructions="Registered, approved AgentERP operations only. Every write requires a signed approval token.",
        log_level="INFO",
    )

    @server.tool(
        name="create_draft_purchase_order",
        description="Create or verify one approved draft purchase order. No confirmation or vendor transmission.",
    )
    def create_draft_purchase_order_tool(
        approval_token: str,
        vendor_id: int,
        company_id: int,
        currency_id: int,
        lines: list[dict[str, Any]],
        date_planned: str | None = None,
        warehouse_id: int | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "vendor_id": vendor_id,
            "company_id": company_id,
            "currency_id": currency_id,
            "lines": lines,
        }
        if date_planned is not None:
            arguments["date_planned"] = date_planned
        if warehouse_id is not None:
            arguments["warehouse_id"] = warehouse_id

        try:
            normalized = validate_draft_purchase_arguments(arguments)
            context = validate_approval_token(signing_key, approval_token, normalized)
            result = create_draft_purchase_order(
                odoo_client,
                operation_key=context.operation_key,
                arguments=normalized,
            )
            LOGGER.info(
                "MCP write completed execution_id=%s tool=create_draft_purchase_order status=%s",
                context.execution_id,
                result["status"],
            )
            return result
        except PermissionError as error:
            LOGGER.warning("MCP write rejected: approval validation failed")
            raise PermissionError(str(error)) from error
        except Exception as error:
            LOGGER.error("MCP write failed: %s", type(error).__name__)
            raise RuntimeError(str(error)) from error

    if include_all_tools:
        for name, contract in TOOL_REGISTRY.items():
            if name == "create_draft_purchase_order":
                continue
            if contract.risk_level == "read":
                _register_read_tool(server, odoo_client, catalog, name)
            elif name in WRITE_HANDLERS:
                _register_generic_write_tool(server, odoo_client, signing_key, name)

    return server


def run_mcp_server() -> None:
    from agent_erp import config

    signing_key = config.mcp_signing_key()
    if not signing_key:
        raise RuntimeError("Set AGENTERP_MCP_SIGNING_KEY before starting the MCP server.")

    odoo_client = OdooClient(
        config.odoo_url(),
        config.odoo_api_key(),
        config.odoo_database(),
    )
    server = build_mcp_server(odoo_client, signing_key)
    server.run(
        transport="streamable-http",
        host=config.mcp_host(),
        port=config.mcp_port(),
        stateless_http=True,
        json_response=True,
    )


if __name__ == "__main__":
    run_mcp_server()
