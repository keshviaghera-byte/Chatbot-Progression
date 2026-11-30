"""V3.5: llm_calls.kind gains 'rewrite' (query rewriting in chat) and 'eval' (admin-run evaluations)

Revision ID: e2a7c4f6b8d1
Revises: d8f1b3c5a7e9
Create Date: 2026-11-30
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e2a7c4f6b8d1"
down_revision: str | Sequence[str] | None = "d8f1b3c5a7e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_llm_calls_kind", "llm_calls", type_="check")
    op.create_check_constraint(
        "ck_llm_calls_kind", "llm_calls", "kind IN ('chat', 'summary', 'rewrite', 'eval')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM llm_calls WHERE kind IN ('rewrite', 'eval')")
    op.drop_constraint("ck_llm_calls_kind", "llm_calls", type_="check")
    op.create_check_constraint("ck_llm_calls_kind", "llm_calls", "kind IN ('chat', 'summary')")
