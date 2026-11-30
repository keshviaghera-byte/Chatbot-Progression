"""V3.5: evaluations from the admin panel (eval_runs) and admin-made test sets (eval_datasets, eval_cases)

Revision ID: f4b9d2e6a8c3
Revises: e2a7c4f6b8d1
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f4b9d2e6a8c3"
down_revision: str | Sequence[str] | None = "e2a7c4f6b8d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=None if nullable else sa.text("now()"),
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "eval_datasets",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.UUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.String(1000), nullable=False, server_default=""),
        sa.Column("created_by", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        _ts("created_at"),
        _ts("updated_at"),
        sa.UniqueConstraint("organization_id", "name", name="uq_eval_datasets_name"),
    )
    op.create_table(
        "eval_cases",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "dataset_id", sa.UUID(), sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answerable", sa.Boolean(), nullable=False),
        sa.Column("expected_sources", JSONB, nullable=False),
        sa.Column("evidence", JSONB, nullable=False),
        sa.Column("expected_facts", JSONB, nullable=False),
        sa.Column("tags", JSONB, nullable=False),
        sa.Column("history", JSONB, nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
        sa.UniqueConstraint("dataset_id", "key", name="uq_eval_cases_key"),
    )
    op.create_index("ix_eval_cases_dataset_id", "eval_cases", ["dataset_id"])
    op.create_table(
        "eval_runs",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("dataset_key", sa.String(64), nullable=False),
        sa.Column("dataset_name", sa.String(100), nullable=False),
        sa.Column("config", JSONB, nullable=False),
        sa.Column("progress", JSONB, nullable=False),
        sa.Column("summary", JSONB),
        sa.Column("result", JSONB),
        sa.Column("estimate", JSONB, nullable=False),
        sa.Column("tokens_used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text()),
        sa.Column("imported_from", sa.String(200), unique=True),
        sa.Column("created_by", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        _ts("created_at"),
        _ts("started_at", nullable=True),
        _ts("finished_at", nullable=True),
        sa.CheckConstraint("kind IN ('retrieval', 'answers')", name="ck_eval_runs_kind"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'cancelling', 'succeeded', 'failed', 'cancelled')",
            name="ck_eval_runs_status",
        ),
        sa.CheckConstraint("source IN ('admin', 'cli', 'import')", name="ck_eval_runs_source"),
    )
    op.create_index("ix_eval_runs_created", "eval_runs", ["created_at"])
    op.create_index("ix_eval_runs_status", "eval_runs", ["status"])


def downgrade() -> None:
    op.drop_table("eval_runs")
    op.drop_table("eval_cases")
    op.drop_table("eval_datasets")
