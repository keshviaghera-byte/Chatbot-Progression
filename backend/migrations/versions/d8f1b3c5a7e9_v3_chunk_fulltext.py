"""V3 step 4: full-text search column on document_chunks for hybrid retrieval

A generated tsvector (English configuration, heading + text) with a GIN index on knowledge-base chunks.
Postgres fills it for existing and new rows, so no re-indexing is needed. See decision D5 in
docs/v3-discussion-notes.md.

Revision ID: d8f1b3c5a7e9
Revises: c5f8a2d4e6b1
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d8f1b3c5a7e9"
down_revision: str | Sequence[str] | None = "c5f8a2d4e6b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TSV = "to_tsvector('english'::regconfig, coalesce(heading, '') || ' ' || text)"


def upgrade() -> None:
    op.add_column(
        "document_chunks",
        sa.Column("search_tsv", postgresql.TSVECTOR(), sa.Computed(TSV, persisted=True), nullable=True),
    )
    op.create_index(
        "ix_document_chunks_kb_tsv",
        "document_chunks",
        ["search_tsv"],
        postgresql_using="gin",
        postgresql_where=sa.text("kind = 'knowledge_base'"),
    )


def downgrade() -> None:
    op.drop_index("ix_document_chunks_kb_tsv", table_name="document_chunks")
    op.drop_column("document_chunks", "search_tsv")
