import asyncio
import hmac
import json
from collections.abc import AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent_erp import config
from agent_erp.approvals.engine import ApprovalEngine, canonical_action_hash
from agent_erp.database.database import get_session_factory
from agent_erp.database.models import ApprovalRequest, ToolInvocation
from agent_erp.execution.manager import TERMINAL_STATES, ExecutionManager
from agent_erp.tools.registry import TOOL_REGISTRY

from .schemas import ApprovalCreate, ApprovalDecision, ApprovalRead, ExecutionCancel, ExecutionCreate, ExecutionRead


def authenticate(
    x_agenterp_api_key: str = Header(default=""),
    x_agenterp_user_id: str = Header(default=""),
) -> str:
    configured = config.api_key()
    if not configured or not hmac.compare_digest(x_agenterp_api_key, configured):
        raise HTTPException(status_code=401, detail="Missing or invalid AgentERP API key.")
    if not x_agenterp_user_id:
        raise HTTPException(status_code=403, detail="Missing AgentERP user identity.")
    return x_agenterp_user_id


def create_app(session_factory=None) -> FastAPI:
    app = FastAPI(title="AgentERP Durable Execution API", version="0.2.0")

    def resolve_factory():
        return session_factory or get_session_factory()

    def get_app_session():
        with resolve_factory()() as session:
            yield session

    def get_owned_execution(session: Session, execution_id: str, actor_id: str):
        execution = ExecutionManager(session).get(execution_id)
        if execution is None:
            raise HTTPException(status_code=404, detail="Execution not found.")
        if execution.requesting_user_id != actor_id:
            raise HTTPException(status_code=403, detail="Not authorized to access this execution.")
        return execution

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/tools")
    def list_tools(
        domain: str | None = None,
        risk_level: str | None = None,
        actor_id: str = Depends(authenticate),
    ) -> list[dict]:
        del actor_id
        items = []
        for contract in TOOL_REGISTRY.values():
            if domain and contract.erp_domain != domain:
                continue
            if risk_level and contract.risk_level != risk_level:
                continue
            items.append(contract.to_dict())
        return items

    @app.post("/api/executions")
    def create_execution(
        payload: ExecutionCreate,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        if payload.requesting_user_id != actor_id:
            raise HTTPException(status_code=403, detail="Cannot create an execution for another user.")
        manager = ExecutionManager(session)
        execution = manager.create(
            requesting_user_id=actor_id,
            workflow_name=payload.workflow_name,
            workflow_version=payload.workflow_version,
            input_payload=payload.input_payload,
            channel=payload.channel,
        )
        manager.transition(execution.id, "QUEUED")
        return ExecutionRead.model_validate(execution)

    @app.get("/api/executions")
    def list_executions(
        limit: int = 100,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        executions = ExecutionManager(session).list_executions(limit, requesting_user_id=actor_id)
        return [ExecutionRead.model_validate(item) for item in executions]

    @app.get("/api/executions/{execution_id}")
    def get_execution(
        execution_id: str,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        execution = get_owned_execution(session, execution_id, actor_id)
        return ExecutionRead.model_validate(execution)

    @app.get("/api/executions/{execution_id}/events")
    def get_events(
        execution_id: str,
        after_sequence: int = 0,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        get_owned_execution(session, execution_id, actor_id)
        events = ExecutionManager(session).events(execution_id, after_sequence)
        return [
            {
                "sequence": event.sequence,
                "event_type": event.event_type,
                "payload": event.payload,
                "created_at": event.created_at.isoformat(),
            }
            for event in events
        ]

    @app.post("/api/executions/{execution_id}/cancel")
    def cancel_execution(
        execution_id: str,
        payload: ExecutionCancel,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        get_owned_execution(session, execution_id, actor_id)
        manager = ExecutionManager(session)
        try:
            execution = manager.transition(
                execution_id,
                "CANCELLED",
                {"reason": payload.reason} if payload.reason else {},
            )
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return ExecutionRead.model_validate(execution)

    @app.post("/api/approvals")
    def create_approval(
        payload: ApprovalCreate,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        if payload.requesting_user_id != actor_id:
            raise HTTPException(status_code=403, detail="Cannot create approval for another user.")
        get_owned_execution(session, payload.execution_id, actor_id)
        invocation = ToolInvocation(
            execution_id=payload.execution_id,
            tool_name=payload.tool_name,
            tool_version=payload.tool_version,
            arguments_hash=canonical_action_hash(
                payload.tool_name,
                payload.tool_version,
                payload.action_arguments,
            ),
        )
        session.add(invocation)
        session.flush()
        engine = ApprovalEngine(session)
        request = engine.create_request(
            execution_id=payload.execution_id,
            tool_invocation=invocation,
            requesting_user_id=actor_id,
            assigned_approver_id=payload.assigned_approver_id,
            assigned_role=payload.assigned_role,
            action_arguments=payload.action_arguments,
            preconditions=payload.preconditions,
            risk_level=payload.risk_level,
        )
        invocation.arguments_hash = request.canonical_action_hash
        session.commit()
        return {"approval_id": request.id, "status": request.status}

    @app.get("/api/approvals")
    def list_approvals(
        status: str | None = None,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        stmt = select(ApprovalRequest).order_by(ApprovalRequest.created_at.desc())
        if status:
            stmt = stmt.where(ApprovalRequest.status == status)
        rows = list(session.execute(stmt).scalars())
        visible = [
            ApprovalRead.model_validate(row)
            for row in rows
            if row.requesting_user_id == actor_id
            or row.assigned_approver_id == actor_id
            or row.assigned_approver_id is None
        ]
        return visible

    @app.get("/api/approvals/{approval_id}")
    def get_approval(
        approval_id: str,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        row = session.get(ApprovalRequest, approval_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Approval request not found.")
        if row.requesting_user_id != actor_id and row.assigned_approver_id not in (None, actor_id):
            raise HTTPException(status_code=403, detail="Not authorized to access this approval.")
        return ApprovalRead.model_validate(row)

    @app.post("/api/approvals/{approval_id}/approve")
    def approve(
        approval_id: str,
        payload: ApprovalDecision,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        try:
            request = ApprovalEngine(session).decide(
                approval_id=approval_id,
                approver_user_id=actor_id,
                decision="APPROVED",
                reason=payload.reason,
                allow_self_approval=False,
            )
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except PermissionError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        return {"approval_id": request.id, "status": request.status}

    @app.post("/api/approvals/{approval_id}/reject")
    def reject(
        approval_id: str,
        payload: ApprovalDecision,
        actor_id: str = Depends(authenticate),
        session: Session = Depends(get_app_session),
    ):
        try:
            request = ApprovalEngine(session).decide(
                approval_id=approval_id,
                approver_user_id=actor_id,
                decision="REJECTED",
                reason=payload.reason,
                allow_self_approval=False,
            )
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except PermissionError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        return {"approval_id": request.id, "status": request.status}

    @app.get("/api/executions/{execution_id}/events/stream")
    async def stream_events(
        execution_id: str,
        request: Request,
        after_sequence: int = 0,
        actor_id: str = Depends(authenticate),
    ) -> StreamingResponse:
        with resolve_factory()() as session:
            get_owned_execution(session, execution_id, actor_id)

        async def generator() -> AsyncIterator[str]:
            last_sequence = after_sequence
            while True:
                if await request.is_disconnected():
                    break
                with resolve_factory()() as session:
                    manager = ExecutionManager(session)
                    execution = manager.get(execution_id)
                    events = manager.events(execution_id, last_sequence)
                if events:
                    for event in events:
                        last_sequence = event.sequence
                        yield f"id: {event.sequence}\n"
                        yield "event: execution\n"
                        data = json.dumps(
                            {
                                "sequence": event.sequence,
                                "event_type": event.event_type,
                                "payload": event.payload,
                            },
                            ensure_ascii=False,
                        )
                        yield f"data: {data}\n\n"
                if execution is not None and execution.state in TERMINAL_STATES:
                    break
                await asyncio.sleep(1)

        return StreamingResponse(generator(), media_type="text/event-stream")

    return app
