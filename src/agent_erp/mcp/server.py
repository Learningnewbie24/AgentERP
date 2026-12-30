"""Streamable HTTP MCP server exposing typed schemas and annotations for all 64 Odoo 20 tools."""

from __future__ import annotations

import logging
from typing import Any

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from agent_erp.integrations.odoo.client import OdooClient
from agent_erp.integrations.odoo.purchase import create_draft_purchase_order, validate_draft_purchase_arguments
from agent_erp.security.approval_context import TOOL_VERSION, validate_approval_token
from agent_erp.tools.executor import WRITE_HANDLERS, execute_tool
from agent_erp.tools.registry import TOOL_REGISTRY, ToolContract
from agent_erp.tools.schemas import PurchaseOrderLine, build_tool_signature

LOGGER = logging.getLogger("agent-erp.mcp")


def _annotations_for(contract: ToolContract) -> ToolAnnotations:
    is_read = contract.risk_level == "read"
    return ToolAnnotations(
        title=f"{contract.erp_domain}: {contract.name}",
        read_only_hint=is_read,
        destructive_hint=False,
        idempotent_hint=is_read or contract.name == "create_draft_purchase_order",
        open_world_hint=False,
    )


def _register_typed_read_tool(
    server: MCPServer,
    odoo_client: OdooClient,
    catalog: dict[str, Any] | None,
    contract: ToolContract,
) -> None:
    name = contract.name

    def read_wrapper(**kwargs: Any) -> dict[str, Any]:
        arguments = {k: v for k, v in kwargs.items() if v is not None}
        try:
            result = execute_tool(odoo_client, name, arguments, catalog=catalog)
            LOGGER.info("MCP read completed tool=%s", name)
            return result
        except Exception as error:
            LOGGER.error("MCP read failed tool=%s error=%s", name, type(error).__name__)
            raise RuntimeError(str(error)) from error

    read_wrapper.__name__ = name
    read_wrapper.__doc__ = contract.description
    read_wrapper.__signature__ = build_tool_signature(contract, include_approval_token=False)  # type: ignore[attr-defined]
    server.tool(
        name=name,
        title=f"{contract.erp_domain}: {name}",
        description=f"[{contract.erp_domain}] {contract.description}",
        annotations=_annotations_for(contract),
    )(read_wrapper)


def _register_typed_write_tool(
    server: MCPServer,
    odoo_client: OdooClient,
    signing_key: str,
    contract: ToolContract,
) -> None:
    name = contract.name

    def write_wrapper(**kwargs: Any) -> dict[str, Any]:
        approval_token = str(kwargs.pop("approval_token", ""))
        arguments = {k: v for k, v in kwargs.items() if v is not None}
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
    write_wrapper.__signature__ = build_tool_signature(contract, include_approval_token=True)  # type: ignore[attr-defined]
    server.tool(
        name=name,
        title=f"{contract.erp_domain}: {name}",
        description=f"[{contract.erp_domain}] {contract.description}",
        annotations=_annotations_for(contract),
    )(write_wrapper)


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
        instructions="Registered, approved AgentERP Odoo 20 tools. Every write requires a signed approval_token.",
        log_level="INFO",
    )

    po_contract = TOOL_REGISTRY["create_draft_purchase_order"]

    @server.tool(
        name="create_draft_purchase_order",
        title="purchasing: create_draft_purchase_order",
        description=f"[purchasing] {po_contract.description}",
        annotations=_annotations_for(po_contract),
    )
    def create_draft_purchase_order_tool(
        approval_token: str,
        vendor_id: int,
        company_id: int,
        currency_id: int,
        lines: list[PurchaseOrderLine],
        date_planned: str | None = None,
        warehouse_id: int | None = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "vendor_id": vendor_id,
            "company_id": company_id,
            "currency_id": currency_id,
            "lines": [line.model_dump() if isinstance(line, PurchaseOrderLine) else line for line in lines],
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
                _register_typed_read_tool(server, odoo_client, catalog, contract)
            elif name in WRITE_HANDLERS:
                _register_typed_write_tool(server, odoo_client, signing_key, contract)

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
