"""V6 step 1: routing and prompt-version records on llm_calls

Revision ID: a6c1e9d3b7f5
Revises: f2b6d8a4c1e3
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a6c1e9d3b7f5"
down_revision: str | Sequence[str] | None = "f2b6d8a4c1e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("llm_calls", sa.Column("requested_model", sa.String(length=128), nullable=True))
    op.add_column("llm_calls", sa.Column("task", sa.String(length=24), nullable=True))
    op.add_column("llm_calls", sa.Column("route", sa.String(length=16), nullable=True))
    op.add_column("llm_calls", sa.Column("prompt_version", sa.String(length=16), nullable=True))


def downgrade() -> None:
    for column in ("prompt_version", "route", "task", "requested_model"):
        op.drop_column("llm_calls", column)
