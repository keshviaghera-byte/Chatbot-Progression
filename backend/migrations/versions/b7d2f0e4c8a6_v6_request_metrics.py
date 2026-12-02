"""V6 step 2: request_metrics (route template, status, duration; nothing personal)

Revision ID: b7d2f0e4c8a6
Revises: a6c1e9d3b7f5
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7d2f0e4c8a6"
down_revision: str | Sequence[str] | None = "a6c1e9d3b7f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "request_metrics",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("method", sa.String(length=8), nullable=False),
        sa.Column("route", sa.String(length=160), nullable=False),
        sa.Column("status", sa.SmallInteger(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_request_metrics_created_at", "request_metrics", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_request_metrics_created_at", table_name="request_metrics")
    op.drop_table("request_metrics")
