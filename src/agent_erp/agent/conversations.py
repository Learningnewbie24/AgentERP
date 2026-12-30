"""Persistent PostgreSQL conversation memory for AgentERP."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agent_erp.database.models import Conversation, ConversationMessage


class ConversationStore:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def create(self, user_id: str, title: str = "New conversation") -> Conversation:
        with self.session_factory() as session:
            row = Conversation(user_id=user_id, title=title[:255] or "New conversation")
            session.add(row)
            session.commit()
            session.refresh(row)
            return row

    def get(self, conversation_id: str, user_id: str | None = None) -> Conversation | None:
        with self.session_factory() as session:
            row = session.get(Conversation, conversation_id)
            if row is None:
                return None
            if user_id is not None and row.user_id != user_id:
                return None
            return row

    def list_for_user(self, user_id: str, limit: int = 20) -> list[Conversation]:
        with self.session_factory() as session:
            stmt = (
                select(Conversation)
                .where(Conversation.user_id == user_id)
                .order_by(Conversation.updated_at.desc())
                .limit(min(max(limit, 1), 100))
            )
            return list(session.execute(stmt).scalars())

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        *,
        execution_id: str | None = None,
        tool_name: str | None = None,
    ) -> ConversationMessage:
        with self.session_factory() as session:
            msg = ConversationMessage(
                conversation_id=conversation_id,
                role=role,
                content=content,
                execution_id=execution_id,
                tool_name=tool_name,
            )
            session.add(msg)
            conv = session.get(Conversation, conversation_id)
            if conv is not None:
                conv.updated_at = datetime.now(UTC)
                if conv.title == "New conversation" and role == "user":
                    conv.title = content.strip().replace("\n", " ")[:60] or "New conversation"
            session.commit()
            session.refresh(msg)
            return msg

    def recent_messages(self, conversation_id: str, limit: int = 12) -> list[ConversationMessage]:
        with self.session_factory() as session:
            stmt = (
                select(ConversationMessage)
                .where(ConversationMessage.conversation_id == conversation_id)
                .order_by(ConversationMessage.created_at.desc())
                .limit(min(max(limit, 1), 100))
            )
            rows = list(session.execute(stmt).scalars())
            rows.reverse()
            return rows
