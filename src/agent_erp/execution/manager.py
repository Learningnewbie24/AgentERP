from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agent_erp.database.models import Execution, ExecutionEvent

VALID_TRANSITIONS = {
    "CREATED": {"QUEUED", "CANCELLED"},
    "QUEUED": {"RUNNING", "CANCELLED"},
    "RUNNING": {"AWAITING_INPUT", "AWAITING_APPROVAL", "COMPLETED", "FAILED", "CANCELLED"},
    "AWAITING_INPUT": {"QUEUED", "CANCELLED"},
    "AWAITING_APPROVAL": {"QUEUED", "CANCELLED"},
    "COMPLETED": set(),
    "FAILED": {"QUEUED"},
    "CANCELLED": set(),
}

TERMINAL_STATES = {"COMPLETED", "FAILED", "CANCELLED"}


class ExecutionManager:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(
        self,
        *,
        requesting_user_id: str,
        workflow_name: str,
        workflow_version: str,
        input_payload: dict,
        channel: str = "fixed",
    ) -> Execution:
        execution = Execution(
            requesting_user_id=requesting_user_id,
            channel=channel,
            workflow_name=workflow_name,
            workflow_version=workflow_version,
            state="CREATED",
            input_payload=input_payload,
        )
        self.session.add(execution)
        self.session.flush()
        self.add_event(execution.id, "EXECUTION_CREATED", {"workflow": workflow_name}, commit=False)
        self.session.commit()
        self.session.refresh(execution)
        return execution

    def get(self, execution_id: str) -> Execution | None:
        return self.session.get(Execution, execution_id)

    def list_executions(self, limit: int = 100, *, requesting_user_id: str | None = None) -> list[Execution]:
        limit = min(max(limit, 1), 500)
        stmt = select(Execution).order_by(Execution.created_at.desc()).limit(limit)
        if requesting_user_id is not None:
            stmt = stmt.where(Execution.requesting_user_id == requesting_user_id)
        return list(self.session.execute(stmt).scalars())

    def transition(self, execution_id: str, new_state: str, payload: dict | None = None) -> Execution:
        execution = self.session.execute(
            select(Execution).where(Execution.id == execution_id).with_for_update()
        ).scalar_one_or_none()
        if execution is None:
            raise LookupError("Execution not found.")
        allowed = VALID_TRANSITIONS.get(execution.state, set())
        if new_state not in allowed:
            raise ValueError(f"Invalid execution transition: {execution.state} -> {new_state}")
        execution.state = new_state
        execution.updated_at = datetime.now(UTC)
        self.session.flush()
        self.add_event(
            execution.id,
            f"EXECUTION_{new_state}",
            payload or {},
            commit=False,
        )
        self.session.commit()
        self.session.refresh(execution)
        return execution

    def set_result(self, execution_id: str, result_payload: dict) -> Execution:
        execution = self.session.get(Execution, execution_id)
        if execution is None:
            raise LookupError("Execution not found.")
        execution.result_payload = result_payload
        execution.updated_at = datetime.now(UTC)
        self.session.commit()
        self.session.refresh(execution)
        return execution

    def add_event(
        self,
        execution_id: str,
        event_type: str,
        payload: dict,
        *,
        commit: bool = True,
    ) -> ExecutionEvent:
        # Lock parent Execution row on backends supporting FOR UPDATE to serialize sequence allocation.
        self.session.execute(select(Execution.id).where(Execution.id == execution_id).with_for_update()).first()
        current_max = self.session.execute(
            select(func.max(ExecutionEvent.sequence)).where(ExecutionEvent.execution_id == execution_id)
        ).scalar()
        sequence = (int(current_max) if current_max is not None else 0) + 1
        event = ExecutionEvent(
            execution_id=execution_id,
            sequence=sequence,
            event_type=event_type,
            payload=payload,
        )
        self.session.add(event)
        self.session.flush()
        if commit:
            self.session.commit()
            self.session.refresh(event)
        return event

    def events(self, execution_id: str, after_sequence: int = 0) -> list[ExecutionEvent]:
        rows = self.session.execute(
            select(ExecutionEvent)
            .where(ExecutionEvent.execution_id == execution_id)
            .where(ExecutionEvent.sequence > after_sequence)
            .order_by(ExecutionEvent.sequence.asc())
        ).scalars()
        return [row for row in rows]
