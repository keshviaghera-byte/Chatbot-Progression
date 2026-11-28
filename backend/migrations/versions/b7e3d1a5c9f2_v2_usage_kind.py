"""V2 step 2: llm_calls.kind (chat or summary) for the usage dashboard and daily limit

See docs/v2-architecture.md §5.1 and §5.2.

Revision ID: b7e3d1a5c9f2
Revises: a1c4e2f9b7d3
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7e3d1a5c9f2"
down_revision: str | Sequence[str] | None = "a1c4e2f9b7d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("llm_calls", sa.Column("kind", sa.String(length=16), server_default="chat", nullable=False))
    # V1 recorded summary calls with status='summary'.
    op.execute("UPDATE llm_calls SET kind = 'summary' WHERE status = 'summary'")
    op.create_check_constraint("ck_llm_calls_kind", "llm_calls", "kind IN ('chat', 'summary')")


def downgrade() -> None:
    op.drop_constraint("ck_llm_calls_kind", "llm_calls", type_="check")
    op.drop_column("llm_calls", "kind")
