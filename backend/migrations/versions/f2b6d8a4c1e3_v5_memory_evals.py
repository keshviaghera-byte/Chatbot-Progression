"""V5 step 7: evaluation runs of kind "memory"

Revision ID: f2b6d8a4c1e3
Revises: e7a1c3d5f9b2
Create Date: 2026-12-01
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f2b6d8a4c1e3"
down_revision: str | Sequence[str] | None = "e7a1c3d5f9b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_eval_runs_kind", "eval_runs", type_="check")
    op.create_check_constraint(
        "ck_eval_runs_kind", "eval_runs", "kind IN ('retrieval', 'answers', 'tools', 'memory')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM eval_runs WHERE kind = 'memory'")
    op.drop_constraint("ck_eval_runs_kind", "eval_runs", type_="check")
    op.create_check_constraint("ck_eval_runs_kind", "eval_runs", "kind IN ('retrieval', 'answers', 'tools')")
