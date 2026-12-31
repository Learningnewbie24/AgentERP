"""Durable single-use MCP approval token ledger.

Revision ID: 20261231_004
Revises: 20261229_003
Create Date: 2026-12-31
"""

import sqlalchemy as sa
from alembic import op

revision = "20261231_004"
down_revision = "20261229_003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mcp_used_tokens",
        sa.Column("operation_key", sa.String(length=64), nullable=False),
        sa.Column("tool_name", sa.String(length=255), nullable=False),
        sa.Column("execution_id", sa.String(length=64), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("operation_key"),
    )


def downgrade() -> None:
    op.drop_table("mcp_used_tokens")
