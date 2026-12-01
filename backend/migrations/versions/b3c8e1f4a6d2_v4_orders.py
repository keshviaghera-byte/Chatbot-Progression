"""V4 step 4: demo orders (orders), read by the get_order_status tool

Revision ID: b3c8e1f4a6d2
Revises: a7d3e9c1b5f2
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b3c8e1f4a6d2"
down_revision: str | Sequence[str] | None = "a7d3e9c1b5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ORDER_STATUSES = (
    "placed",
    "confirmed",
    "packed",
    "shipped",
    "in_transit",
    "reached_hub",
    "out_for_delivery",
    "delivered",
    "delivery_attempted",
    "rto_initiated",
    "rto_completed",
    "cancelled",
    "return_requested",
    "pickup_scheduled",
    "picked_up",
    "refund_initiated",
    "refund_completed",
)


def upgrade() -> None:
    op.create_table(
        "orders",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.UUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("order_number", sa.String(16), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expected_delivery", sa.Date()),
        sa.Column("delivered_on", sa.Date()),
        sa.Column("items", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("total_inr", sa.Integer(), nullable=False),
        sa.Column("payment_method", sa.String(32), nullable=False),
        sa.Column("awb", sa.String(32)),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("organization_id", "order_number", name="uq_orders_org_number"),
        sa.CheckConstraint(f"status IN {ORDER_STATUSES}", name="ck_orders_status"),
    )
    op.create_index("ix_orders_user_placed", "orders", ["user_id", "placed_at"])


def downgrade() -> None:
    op.drop_table("orders")
