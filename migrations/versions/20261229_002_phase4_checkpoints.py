"""Phase 4 durable LangGraph checkpoint tables.

Revision ID: 20261229_002
Revises: 20261229_001
Create Date: 2026-12-29
"""

import sqlalchemy as sa
from alembic import op

revision = "20261229_002"
down_revision = "20261229_001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_checkpoints",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("checkpoint_ns", sa.String(length=128), nullable=False),
        sa.Column("checkpoint_id", sa.String(length=128), nullable=False),
        sa.Column("parent_checkpoint_id", sa.String(length=128), nullable=True),
        sa.Column("checkpoint_type", sa.String(length=64), nullable=False),
        sa.Column("checkpoint_blob", sa.LargeBinary(), nullable=False),
        sa.Column("metadata_type", sa.String(length=64), nullable=False),
        sa.Column("metadata_blob", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("thread_id", "checkpoint_ns", "checkpoint_id", name="uq_agent_checkpoint_key"),
    )
    op.create_index("ix_agent_checkpoints_thread_id", "agent_checkpoints", ["thread_id"])
    op.create_table(
        "agent_checkpoint_writes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("checkpoint_ns", sa.String(length=128), nullable=False),
        sa.Column("checkpoint_id", sa.String(length=128), nullable=False),
        sa.Column("task_id", sa.String(length=128), nullable=False),
        sa.Column("task_path", sa.String(length=255), nullable=False),
        sa.Column("write_idx", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(length=128), nullable=False),
        sa.Column("value_type", sa.String(length=64), nullable=False),
        sa.Column("value_blob", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "thread_id",
            "checkpoint_ns",
            "checkpoint_id",
            "task_id",
            "write_idx",
            name="uq_agent_checkpoint_write_key",
        ),
    )
    op.create_index("ix_agent_checkpoint_writes_thread_id", "agent_checkpoint_writes", ["thread_id"])


def downgrade() -> None:
    op.drop_index("ix_agent_checkpoint_writes_thread_id", table_name="agent_checkpoint_writes")
    op.drop_table("agent_checkpoint_writes")
    op.drop_index("ix_agent_checkpoints_thread_id", table_name="agent_checkpoints")
    op.drop_table("agent_checkpoints")
