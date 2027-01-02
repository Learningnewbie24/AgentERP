"""Streamable HTTP MCP server exposing typed schemas and annotations for all 64 Odoo 20 tools."""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import threading
from typing import Any, Protocol

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agent_erp.database.models import MCPUsedToken
from agent_erp.errors import classify_error
from agent_erp.integrations.odoo.client import (
    OdooClient,
    OdooTimeoutError,
    OdooUnknownOutcomeError,
    OdooVerificationError,
)
from agent_erp.integrations.odoo.purchase import create_draft_purchase_order, validate_draft_purchase_arguments
from agent_erp.security.approval_context import TOOL_VERSION, validate_approval_token
from agent_erp.tools.executor import WRITE_HANDLERS, execute_tool
from agent_erp.tools.registry import TOOL_REGISTRY, ToolContract
from agent_erp.tools.responses import standardize_tool_response
from agent_erp.tools.schemas import PurchaseOrderLine, build_tool_signature

LOGGER = logging.getLogger("agent-erp.mcp")

_UNKNOWN_OUTCOME_ERRORS = (TimeoutError, OdooTimeoutError, OdooUnknownOutcomeError, OdooVerificationError)


def _tool_error(error: Exception, *, outcome: str | None = None, is_write: bool = False) -> ToolError:
    """Encode normalized ErrorInfo inside ToolError so MCP clients preserve exact error semantics."""
    info = classify_error(error, is_write=is_write)
    payload = info.to_dict()
    if outcome is not None:
        payload["outcome"] = outcome
    return ToolError(json.dumps(payload, ensure_ascii=False))


class UsedTokenStore(Protocol):
    def claim(self, op_key: str, *, tool_name: str, execution_id: str) -> None: ...


class InMemoryUsedTokenStore:
    """Thread-safe fallback single-use store for isolated in-process tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._used: set[str] = set()

    def claim(self, op_key: str, *, tool_name: str, execution_id: str) -> None:
        del tool_name, execution_id
        with self._lock:
            if op_key in self._used:
                raise PermissionError("This approval token / operation key has already been used.")
            self._used.add(op_key)


class SQLAlchemyUsedTokenStore:
    """Durable single-use operation-key ledger backed by PostgreSQL (or SQLite in tests)."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def ensure_schema(self) -> None:
        bind = self.session_factory.kw.get("bind")
        if bind is not None:
            MCPUsedToken.__table__.create(bind=bind, checkfirst=True)  # type: ignore[attr-defined]

    def claim(self, op_key: str, *, tool_name: str, execution_id: str) -> None:
        with self.session_factory() as session:
            session.add(
                MCPUsedToken(
                    operation_key=op_key,
                    tool_name=tool_name,
                    execution_id=execution_id,
                )
            )
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise PermissionError("This approval token / operation key has already been used.") from error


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
            raise _tool_error(error, outcome="FAILED") from error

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
    token_store: UsedTokenStore,
    contract: ToolContract,
) -> None:
    name = contract.name

    def write_wrapper(**kwargs: Any) -> dict[str, Any]:
        approval_token = str(kwargs.pop("approval_token", ""))
        arguments = {k: v for k, v in kwargs.items() if v is not None}
        try:
            context = validate_approval_token(
                signing_key,
                approval_token,
                arguments,
                tool_name=name,
                tool_version=contract.version,
            )
            token_store.claim(context.operation_key, tool_name=name, execution_id=context.execution_id)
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
            LOGGER.warning("MCP write rejected tool=%s: %s", name, error)
            raise _tool_error(error, outcome="FAILED", is_write=True) from error
        except _UNKNOWN_OUTCOME_ERRORS as error:
            LOGGER.error("MCP write unknown outcome tool=%s error=%s", name, type(error).__name__)
            raise _tool_error(error, outcome="UNKNOWN", is_write=True) from error
        except Exception as error:
            LOGGER.error("MCP write failed tool=%s error=%s", name, type(error).__name__)
            raise _tool_error(error, outcome="FAILED", is_write=True) from error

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
    token_store: UsedTokenStore | None = None,
) -> MCPServer:
    store: UsedTokenStore = token_store if token_store is not None else InMemoryUsedTokenStore()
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
            store.claim(
                context.operation_key,
                tool_name="create_draft_purchase_order",
                execution_id=context.execution_id,
            )
            result = create_draft_purchase_order(
                odoo_client,
                operation_key=context.operation_key,
                arguments=normalized,
            )
            standardized = standardize_tool_response("create_draft_purchase_order", result, arguments=normalized)
            LOGGER.info(
                "MCP write completed execution_id=%s tool=create_draft_purchase_order status=%s",
                context.execution_id,
                standardized.get("status"),
            )
            return standardized
        except PermissionError as error:
            LOGGER.warning("MCP write rejected: %s", error)
            raise _tool_error(error, outcome="FAILED", is_write=True) from error
        except _UNKNOWN_OUTCOME_ERRORS as error:
            LOGGER.error("MCP write unknown outcome: %s", type(error).__name__)
            raise _tool_error(error, outcome="UNKNOWN", is_write=True) from error
        except Exception as error:
            LOGGER.error("MCP write failed: %s", type(error).__name__)
            raise _tool_error(error, outcome="FAILED", is_write=True) from error

    if include_all_tools:
        for name, contract in TOOL_REGISTRY.items():
            if name == "create_draft_purchase_order":
                continue
            if contract.risk_level == "read":
                _register_typed_read_tool(server, odoo_client, catalog, contract)
            elif name in WRITE_HANDLERS:
                _register_typed_write_tool(server, odoo_client, signing_key, store, contract)

    return server


def is_loopback_host(host: str) -> bool:
    cleaned = (host or "").strip().lower()
    if cleaned in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def validate_mcp_server_settings(*, auth_secret: str, host: str) -> None:
    if not (auth_secret or "").strip():
        raise RuntimeError("Set AGENTERP_MCP_AUTH_SECRET before starting the MCP server.")
    if not is_loopback_host(host):
        raise RuntimeError(
            f"Refusing to start MCP server on non-loopback host {host!r}. "
            "AgentERP is a single-user local MVP; bind to 127.0.0.1, ::1, or localhost."
        )


class _BearerAuthMiddleware:
    """Require `Authorization: Bearer <secret>` on every HTTP request (reads and writes)."""

    def __init__(self, app: Any, secret: str) -> None:
        self.app = app
        self._expected = f"Bearer {secret}".encode()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            headers = dict(scope.get("headers") or [])
            provided = headers.get(b"authorization", b"")
            if not hmac.compare_digest(provided, self._expected):
                body = json.dumps({"error": "Unauthorized: missing or invalid MCP bearer token."}).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode("ascii")),
                            (b"www-authenticate", b"Bearer"),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def build_mcp_http_app(
    server: MCPServer,
    *,
    auth_secret: str,
    host: str = "127.0.0.1",
    streamable_http_path: str = "/mcp",
    json_response: bool = True,
    stateless_http: bool = True,
) -> Any:
    validate_mcp_server_settings(auth_secret=auth_secret, host=host)
    starlette_app = server.streamable_http_app(
        streamable_http_path=streamable_http_path,
        json_response=json_response,
        stateless_http=stateless_http,
        host=host,
    )
    return _BearerAuthMiddleware(starlette_app, auth_secret.strip())


def run_mcp_server() -> None:
    import uvicorn

    from agent_erp import config
    from agent_erp.database.database import get_session_factory

    signing_key = config.mcp_signing_key()
    if not signing_key:
        raise RuntimeError("Set AGENTERP_MCP_SIGNING_KEY before starting the MCP server.")
    auth_secret = config.mcp_auth_secret()
    host = config.mcp_host()
    validate_mcp_server_settings(auth_secret=auth_secret, host=host)
    config.database_url()
    token_store = SQLAlchemyUsedTokenStore(get_session_factory())
    token_store.ensure_schema()

    odoo_client = OdooClient(
        config.odoo_url(),
        config.odoo_api_key(),
        config.odoo_database(),
    )
    server = build_mcp_server(odoo_client, signing_key, token_store=token_store)
    app = build_mcp_http_app(server, auth_secret=auth_secret, host=host)
    uvicorn.run(app, host=host, port=config.mcp_port())


if __name__ == "__main__":
    run_mcp_server()
