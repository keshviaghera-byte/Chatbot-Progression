"""V4 step 5: confirmations on tool calls, and support tickets

Revision ID: c9d4f2a7e1b3
Revises: b3c8e1f4a6d2
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9d4f2a7e1b3"
down_revision: str | Sequence[str] | None = "b3c8e1f4a6d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = ("ok", "invalid_args", "unknown_tool", "forbidden", "timeout", "error", "skipped")
NEW = (*OLD, "awaiting_confirmation", "confirmed", "rejected")
TICKET_STATUSES = ("open", "closed")
TICKET_TOPICS = ("order", "delivery", "return_refund", "payment", "product", "account", "other")


def upgrade() -> None:
    op.alter_column("tool_calls", "status", type_=sa.String(24))
    op.drop_constraint("ck_tool_calls_status", "tool_calls", type_="check")
    op.create_check_constraint("ck_tool_calls_status", "tool_calls", f"status IN {NEW}")
    op.add_column("tool_calls", sa.Column("expires_at", sa.DateTime(timezone=True)))
    op.add_column("tool_calls", sa.Column("decided_at", sa.DateTime(timezone=True)))

    op.create_table(
        "support_tickets",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("number", sa.BigInteger(), sa.Identity(), nullable=False, unique=True),
        sa.Column(
            "organization_id",
            sa.UUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("conversation_id", sa.UUID(), sa.ForeignKey("conversations.id", ondelete="SET NULL")),
        sa.Column("action_id", sa.UUID(), sa.ForeignKey("tool_calls.id", ondelete="SET NULL"), unique=True),
        sa.Column("topic", sa.String(24), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("order_number", sa.String(16)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(f"status IN {TICKET_STATUSES}", name="ck_support_tickets_status"),
        sa.CheckConstraint(f"topic IN {TICKET_TOPICS}", name="ck_support_tickets_topic"),
    )
    op.create_index("ix_support_tickets_status_created", "support_tickets", ["status", "created_at"])


def downgrade() -> None:
    op.drop_table("support_tickets")
    op.execute(f"DELETE FROM tool_calls WHERE status NOT IN {OLD}")
    op.drop_column("tool_calls", "decided_at")
    op.drop_column("tool_calls", "expires_at")
    op.drop_constraint("ck_tool_calls_status", "tool_calls", type_="check")
    op.create_check_constraint("ck_tool_calls_status", "tool_calls", f"status IN {OLD}")
    op.alter_column("tool_calls", "status", type_=sa.String(16))
