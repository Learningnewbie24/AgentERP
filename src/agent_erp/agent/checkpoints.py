"""SQLAlchemy-backed LangGraph checkpointer (works on PostgreSQL and SQLite)."""

from __future__ import annotations

import threading
from collections.abc import Iterator, Sequence
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
)
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from agent_erp.database.models import AgentCheckpoint, AgentCheckpointWrite

_SCRUB_KEYS = frozenset({"approval_token", "_pending_token"})


def _scrub_tokens(value: Any) -> Any:
    """Defense in depth: never persist approval tokens in checkpoint blobs."""
    if isinstance(value, dict):
        return {k: "[REDACTED]" if k in _SCRUB_KEYS else _scrub_tokens(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_tokens(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_tokens(item) for item in value)
    return value


class SQLAlchemyCheckpointSaver(BaseCheckpointSaver[str]):
    """Durable LangGraph checkpoint storage backed by AgentERP's SQLAlchemy database."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        super().__init__()
        self.session_factory = session_factory
        self._lock = threading.RLock()

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        configurable = config.get("configurable", {})
        thread_id = str(configurable.get("thread_id", ""))
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        checkpoint_id = get_checkpoint_id(config)
        if not thread_id:
            return None

        with self._lock, self.session_factory() as session:
            stmt = select(AgentCheckpoint).where(
                AgentCheckpoint.thread_id == thread_id,
                AgentCheckpoint.checkpoint_ns == checkpoint_ns,
            )
            if checkpoint_id:
                stmt = stmt.where(AgentCheckpoint.checkpoint_id == checkpoint_id)
            else:
                stmt = stmt.order_by(AgentCheckpoint.checkpoint_id.desc()).limit(1)
            row = session.execute(stmt).scalars().first()
            if row is None:
                return None

            write_rows = list(
                session.execute(
                    select(AgentCheckpointWrite)
                    .where(
                        AgentCheckpointWrite.thread_id == thread_id,
                        AgentCheckpointWrite.checkpoint_ns == checkpoint_ns,
                        AgentCheckpointWrite.checkpoint_id == row.checkpoint_id,
                    )
                    .order_by(AgentCheckpointWrite.write_idx.asc())
                ).scalars()
            )

        checkpoint: Checkpoint = self.serde.loads_typed((row.checkpoint_type, row.checkpoint_blob))
        metadata: CheckpointMetadata = self.serde.loads_typed((row.metadata_type, row.metadata_blob))
        pending_writes = [
            (w.task_id, w.channel, self.serde.loads_typed((w.value_type, w.value_blob))) for w in write_rows
        ]
        parent_config: RunnableConfig | None = None
        if row.parent_checkpoint_id:
            parent_config = {
                "configurable": {
                    "thread_id": row.thread_id,
                    "checkpoint_ns": row.checkpoint_ns,
                    "checkpoint_id": row.parent_checkpoint_id,
                }
            }
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": row.thread_id,
                    "checkpoint_ns": row.checkpoint_ns,
                    "checkpoint_id": row.checkpoint_id,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_config,
            pending_writes=pending_writes,
        )

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        del filter
        stmt = select(AgentCheckpoint).order_by(AgentCheckpoint.checkpoint_id.desc())
        if config:
            configurable = config.get("configurable", {})
            if configurable.get("thread_id"):
                stmt = stmt.where(AgentCheckpoint.thread_id == str(configurable["thread_id"]))
            if "checkpoint_ns" in configurable:
                stmt = stmt.where(AgentCheckpoint.checkpoint_ns == str(configurable["checkpoint_ns"]))
            if configurable.get("checkpoint_id"):
                stmt = stmt.where(AgentCheckpoint.checkpoint_id == str(configurable["checkpoint_id"]))
        if before:
            before_id = get_checkpoint_id(before)
            if before_id:
                stmt = stmt.where(AgentCheckpoint.checkpoint_id < before_id)
        if limit is not None:
            stmt = stmt.limit(limit)

        with self._lock, self.session_factory() as session:
            rows = list(session.execute(stmt).scalars())

        for row in rows:
            checkpoint: Checkpoint = self.serde.loads_typed((row.checkpoint_type, row.checkpoint_blob))
            metadata: CheckpointMetadata = self.serde.loads_typed((row.metadata_type, row.metadata_blob))
            parent_config: RunnableConfig | None = None
            if row.parent_checkpoint_id:
                parent_config = {
                    "configurable": {
                        "thread_id": row.thread_id,
                        "checkpoint_ns": row.checkpoint_ns,
                        "checkpoint_id": row.parent_checkpoint_id,
                    }
                }
            yield CheckpointTuple(
                config={
                    "configurable": {
                        "thread_id": row.thread_id,
                        "checkpoint_ns": row.checkpoint_ns,
                        "checkpoint_id": row.checkpoint_id,
                    }
                },
                checkpoint=checkpoint,
                metadata=metadata,
                parent_config=parent_config,
                pending_writes=[],
            )

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        del new_versions
        configurable = config["configurable"]
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        parent_checkpoint_id = configurable.get("checkpoint_id")
        checkpoint_id = str(checkpoint["id"])
        cp_type, cp_blob = self.serde.dumps_typed(_scrub_tokens(checkpoint))
        md_type, md_blob = self.serde.dumps_typed(_scrub_tokens(metadata))

        with self._lock, self.session_factory() as session:
            existing = session.execute(
                select(AgentCheckpoint).where(
                    AgentCheckpoint.thread_id == thread_id,
                    AgentCheckpoint.checkpoint_ns == checkpoint_ns,
                    AgentCheckpoint.checkpoint_id == checkpoint_id,
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    AgentCheckpoint(
                        thread_id=thread_id,
                        checkpoint_ns=checkpoint_ns,
                        checkpoint_id=checkpoint_id,
                        parent_checkpoint_id=str(parent_checkpoint_id) if parent_checkpoint_id else None,
                        checkpoint_type=cp_type,
                        checkpoint_blob=cp_blob,
                        metadata_type=md_type,
                        metadata_blob=md_blob,
                    )
                )
            else:
                existing.checkpoint_type = cp_type
                existing.checkpoint_blob = cp_blob
                existing.metadata_type = md_type
                existing.metadata_blob = md_blob
            session.commit()

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        configurable = config["configurable"]
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        checkpoint_id = str(configurable["checkpoint_id"])

        with self._lock, self.session_factory() as session:
            for idx, (channel, value) in enumerate(writes):
                write_idx = WRITES_IDX_MAP.get(channel, idx)
                val_type, val_blob = self.serde.dumps_typed(_scrub_tokens(value))
                existing = session.execute(
                    select(AgentCheckpointWrite).where(
                        AgentCheckpointWrite.thread_id == thread_id,
                        AgentCheckpointWrite.checkpoint_ns == checkpoint_ns,
                        AgentCheckpointWrite.checkpoint_id == checkpoint_id,
                        AgentCheckpointWrite.task_id == task_id,
                        AgentCheckpointWrite.write_idx == write_idx,
                    )
                ).scalar_one_or_none()
                if existing is None:
                    session.add(
                        AgentCheckpointWrite(
                            thread_id=thread_id,
                            checkpoint_ns=checkpoint_ns,
                            checkpoint_id=checkpoint_id,
                            task_id=task_id,
                            task_path=task_path,
                            write_idx=write_idx,
                            channel=channel,
                            value_type=val_type,
                            value_blob=val_blob,
                        )
                    )
                else:
                    existing.channel = channel
                    existing.value_type = val_type
                    existing.value_blob = val_blob
            session.commit()

    def delete_thread(self, thread_id: str) -> None:
        with self._lock, self.session_factory() as session:
            session.execute(delete(AgentCheckpointWrite).where(AgentCheckpointWrite.thread_id == thread_id))
            session.execute(delete(AgentCheckpoint).where(AgentCheckpoint.thread_id == thread_id))
            session.commit()
