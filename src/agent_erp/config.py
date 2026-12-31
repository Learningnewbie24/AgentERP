"""Centralized environment-driven configuration for AgentERP."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"

load_dotenv(ENV_FILE, override=False)


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _get_int(name: str, default: int) -> int:
    raw = _get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as error:
        raise RuntimeError(f"Environment variable {name} must be an integer; got {raw!r}.") from error


def require_env(name: str) -> str:
    value = _get(name)
    if not value:
        raise RuntimeError(f"Required environment variable {name} is not set. Configure it in .env or the shell.")
    return value


def database_url() -> str:
    """Return the PostgreSQL (or explicitly configured) SQLAlchemy URL from AGENTERP_DATABASE_URL."""
    return require_env("AGENTERP_DATABASE_URL")


def odoo_url() -> str:
    return require_env("ODOO_URL")


def odoo_api_key() -> str:
    return require_env("ODOO_API_KEY")


def odoo_database() -> str | None:
    return _get("ODOO_DATABASE") or None


def ollama_base_url() -> str:
    return require_env("OLLAMA_BASE_URL")


def ollama_model() -> str:
    return require_env("OLLAMA_MODEL")


def ollama_num_ctx() -> int:
    return _get_int("OLLAMA_NUM_CTX", 8192)


def api_key() -> str:
    return _get("AGENTERP_API_KEY")


def api_host() -> str:
    return _get("AGENTERP_API_HOST", "127.0.0.1")


def api_port() -> int:
    return _get_int("AGENTERP_API_PORT", 8776)


def api_url() -> str:
    return _get("AGENTERP_API_URL") or f"http://{api_host()}:{api_port()}"


def mcp_signing_key() -> str:
    return _get("AGENTERP_MCP_SIGNING_KEY")


def mcp_auth_secret() -> str:
    return _get("AGENTERP_MCP_AUTH_SECRET")


def mcp_host() -> str:
    return _get("AGENTERP_MCP_HOST", "127.0.0.1")


def mcp_port() -> int:
    return _get_int("AGENTERP_MCP_PORT", 8765)


def mcp_url() -> str:
    return _get("AGENTERP_MCP_URL") or f"http://{mcp_host()}:{mcp_port()}/mcp"


def cli_user_id() -> str:
    return _get("AGENTERP_USER_ID", "cli-user")


def cli_approver_id() -> str:
    return _get("AGENTERP_APPROVER_ID", "cli-approver")


def catalog_path() -> Path:
    return Path(_get("AGENTERP_CATALOG_PATH", "odoo-catalog.json"))


def use_mcp() -> bool:
    return _get("AGENTERP_USE_MCP", "false").lower() in {"1", "true", "yes", "on"}
