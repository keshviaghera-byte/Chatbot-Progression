"""V4 step 2: tool calls (tool_calls) and demo product data (products)

Revision ID: a7d3e9c1b5f2
Revises: f4b9d2e6a8c3
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7d3e9c1b5f2"
down_revision: str | Sequence[str] | None = "f4b9d2e6a8c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
TOOL_CALL_STATUSES = ("ok", "invalid_args", "unknown_tool", "forbidden", "timeout", "error", "skipped")


def _ts(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "products",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.UUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sku", sa.String(32), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("category", sa.String(100), nullable=False),
        sa.Column("section", sa.String(100)),
        sa.Column("price_inr", sa.Integer(), nullable=False),
        sa.Column("fulfilment", sa.String(32), nullable=False),
        sa.Column("seller", sa.String(100)),
        sa.Column("warranty", sa.String(200), nullable=False),
        sa.Column("no_cost_emi", sa.Boolean(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("source", sa.String(100), nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
        sa.UniqueConstraint("organization_id", "sku", name="uq_products_org_sku"),
    )
    op.create_table(
        "tool_calls",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.UUID(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("message_id", sa.UUID(), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("tool", sa.String(64), nullable=False),
        sa.Column("call_id", sa.String(128), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("arguments", JSONB, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("result", JSONB),
        sa.Column("error", sa.Text()),
        sa.Column("latency_ms", sa.Integer()),
        _ts("created_at"),
        sa.CheckConstraint(f"status IN {TOOL_CALL_STATUSES}", name="ck_tool_calls_status"),
    )
    op.create_index("ix_tool_calls_message_id", "tool_calls", ["message_id"])
    op.create_index("ix_tool_calls_created", "tool_calls", ["created_at"])
    op.create_index("ix_tool_calls_tool_created", "tool_calls", ["tool", "created_at"])


def downgrade() -> None:
    op.drop_table("tool_calls")
    op.drop_table("products")
