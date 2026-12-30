"""Trusted approval binding and canonical operation-key helpers."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

DEFAULT_TOOL_NAME = "create_draft_purchase_order"
TOOL_VERSION = "1.0.0"


@dataclass(frozen=True)
class ApprovalContext:
    execution_id: str
    requesting_user_id: str
    mapped_odoo_identity: str
    approval_id: str
    approval_status: str
    approval_expiry: str
    operation_key: str
    canonical_action_hash: str
    tool_name: str = DEFAULT_TOOL_NAME
    tool_version: str = TOOL_VERSION


def _utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def canonical_action_hash(
    arguments: dict[str, Any],
    *,
    tool_name: str = DEFAULT_TOOL_NAME,
    tool_version: str = TOOL_VERSION,
) -> str:
    return hashlib.sha256(
        canonical_json(
            {
                "tool": tool_name,
                "tool_version": tool_version,
                "arguments": arguments,
            }
        ).encode("utf-8")
    ).hexdigest()


def operation_key(
    execution_id: str,
    action_hash: str,
    *,
    tool_name: str = DEFAULT_TOOL_NAME,
    tool_version: str = TOOL_VERSION,
) -> str:
    return hashlib.sha256(
        canonical_json(
            {
                "execution_id": execution_id,
                "tool": tool_name,
                "tool_version": tool_version,
                "action_hash": action_hash,
            }
        ).encode("utf-8")
    ).hexdigest()


def issue_approval_token(
    signing_key: str,
    *,
    execution_id: str,
    requesting_user_id: str,
    mapped_odoo_identity: str,
    approval_id: str,
    arguments: dict[str, Any],
    tool_name: str = DEFAULT_TOOL_NAME,
    tool_version: str = TOOL_VERSION,
    expiry: datetime | None = None,
) -> str:
    action_hash = canonical_action_hash(arguments, tool_name=tool_name, tool_version=tool_version)
    key = operation_key(execution_id, action_hash, tool_name=tool_name, tool_version=tool_version)
    expiry = expiry or datetime.now(UTC) + timedelta(minutes=15)
    context = ApprovalContext(
        execution_id=execution_id,
        requesting_user_id=requesting_user_id,
        mapped_odoo_identity=mapped_odoo_identity,
        approval_id=approval_id,
        approval_status="APPROVED",
        approval_expiry=_utc_iso(expiry),
        operation_key=key,
        canonical_action_hash=action_hash,
        tool_name=tool_name,
        tool_version=tool_version,
    )
    return jwt.encode(asdict(context), signing_key, algorithm="HS256")


def validate_approval_token(
    signing_key: str,
    token: str,
    arguments: dict[str, Any],
    *,
    tool_name: str = DEFAULT_TOOL_NAME,
    tool_version: str = TOOL_VERSION,
    now: datetime | None = None,
) -> ApprovalContext:
    try:
        payload = jwt.decode(
            token,
            signing_key,
            algorithms=["HS256"],
        )
    except jwt.PyJWTError as error:
        raise PermissionError("The MCP write approval token is invalid.") from error

    required = {
        "execution_id",
        "requesting_user_id",
        "mapped_odoo_identity",
        "approval_id",
        "approval_status",
        "approval_expiry",
        "operation_key",
        "canonical_action_hash",
    }
    if not required.issubset(payload):
        raise PermissionError("The MCP write approval token is incomplete.")

    token_tool_name = str(payload.get("tool_name") or DEFAULT_TOOL_NAME)
    token_tool_version = str(payload.get("tool_version") or TOOL_VERSION)
    if token_tool_name != tool_name or token_tool_version != tool_version:
        raise PermissionError("The approval token is not valid for this tool or version.")

    context = ApprovalContext(
        execution_id=payload["execution_id"],
        requesting_user_id=payload["requesting_user_id"],
        mapped_odoo_identity=payload["mapped_odoo_identity"],
        approval_id=payload["approval_id"],
        approval_status=payload["approval_status"],
        approval_expiry=payload["approval_expiry"],
        operation_key=payload["operation_key"],
        canonical_action_hash=payload["canonical_action_hash"],
        tool_name=token_tool_name,
        tool_version=token_tool_version,
    )
    if context.approval_status != "APPROVED":
        raise PermissionError("The MCP write approval is not approved.")

    now = now or datetime.now(UTC)
    try:
        expiry = datetime.fromisoformat(context.approval_expiry)
    except ValueError as error:
        raise PermissionError("The MCP write approval expiry is invalid.") from error
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=UTC)
    if now.astimezone(UTC) >= expiry.astimezone(UTC):
        raise PermissionError("The MCP write approval has expired.")

    expected_hash = canonical_action_hash(arguments, tool_name=tool_name, tool_version=tool_version)
    if not hmac.compare_digest(context.canonical_action_hash, expected_hash):
        raise PermissionError("The approved action arguments have changed.")

    expected_key = operation_key(
        context.execution_id,
        expected_hash,
        tool_name=tool_name,
        tool_version=tool_version,
    )
    if not hmac.compare_digest(context.operation_key, expected_key):
        raise PermissionError("The operation key does not match the approved execution.")

    return context
