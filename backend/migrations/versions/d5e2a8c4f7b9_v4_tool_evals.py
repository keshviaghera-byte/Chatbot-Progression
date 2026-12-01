"""V4 step 8: evaluation runs of kind "tools"

Revision ID: d5e2a8c4f7b9
Revises: c9d4f2a7e1b3
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d5e2a8c4f7b9"
down_revision: str | Sequence[str] | None = "c9d4f2a7e1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_eval_runs_kind", "eval_runs", type_="check")
    op.create_check_constraint("ck_eval_runs_kind", "eval_runs", "kind IN ('retrieval', 'answers', 'tools')")


def downgrade() -> None:
    op.execute("DELETE FROM eval_runs WHERE kind = 'tools'")
    op.drop_constraint("ck_eval_runs_kind", "eval_runs", type_="check")
    op.create_check_constraint("ck_eval_runs_kind", "eval_runs", "kind IN ('retrieval', 'answers')")
