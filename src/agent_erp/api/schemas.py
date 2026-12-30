from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class ExecutionCreate(BaseModel):
    workflow_name: str = Field(min_length=1, max_length=255)
    workflow_version: str = Field(min_length=1, max_length=32)
    requesting_user_id: str = Field(min_length=1, max_length=36)
    input_payload: dict[str, Any] = Field(default_factory=dict)
    channel: str = "api"


class ExecutionRead(BaseModel):
    id: str
    requesting_user_id: str
    channel: str
    workflow_name: str
    workflow_version: str
    state: str
    input_payload: dict[str, Any]
    result_payload: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ApprovalCreate(BaseModel):
    execution_id: str
    tool_name: str
    tool_version: str
    requesting_user_id: str
    action_arguments: dict[str, Any]
    preconditions: dict[str, Any] = Field(default_factory=dict)
    risk_level: str = "write"
    assigned_approver_id: str | None = None
    assigned_role: str | None = None


class ApprovalDecision(BaseModel):
    reason: str | None = None


class ApprovalRead(BaseModel):
    id: str
    execution_id: str
    requesting_user_id: str
    assigned_approver_id: str | None
    assigned_role: str | None
    action_name: str
    action_arguments: dict[str, Any]
    preconditions: dict[str, Any]
    risk_level: str
    status: str
    expires_at: datetime
    created_at: datetime

    model_config = {"from_attributes": True}


class ExecutionCancel(BaseModel):
    reason: str | None = None
