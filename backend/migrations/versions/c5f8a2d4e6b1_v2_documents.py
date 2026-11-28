"""V2 step 3: documents, pages, chunks (pgvector + HNSW), message sources, knowledge gaps

See docs/v2-architecture.md §5.1 and §5.2.

Revision ID: c5f8a2d4e6b1
Revises: b7e3d1a5c9f2
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "c5f8a2d4e6b1"
down_revision: str | Sequence[str] | None = "b7e3d1a5c9f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=nullable)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "documents",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("owner_user_id", sa.UUID(), nullable=True),
        sa.Column("conversation_id", sa.UUID(), nullable=True),
        sa.Column("uploaded_by", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("filename", sa.String(200), nullable=False),
        sa.Column("media_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.LargeBinary(), nullable=False),
        sa.Column("storage_key", sa.String(128), nullable=False),
        sa.Column("category", sa.String(64), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("replaces_document_id", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(16), nullable=True),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("priority", sa.SmallInteger(), nullable=False),
        sa.Column("claim_token", sa.Integer(), server_default="0", nullable=False),
        sa.Column("run_attempts", sa.Integer(), server_default="0", nullable=False),
        _ts("available_at"),
        sa.Column("job_kind", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("warnings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("char_count", sa.Integer(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=True),
        sa.Column("index_config", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.CheckConstraint("kind IN ('knowledge_base', 'attachment')", name="ck_documents_kind"),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'indexed', 'failed')", name="ck_documents_status"
        ),
        sa.CheckConstraint("job_kind IN ('index', 'reindex', 'model_switch')", name="ck_documents_job_kind"),
        sa.CheckConstraint("octet_length(sha256) = 32", name="ck_documents_sha256_len"),
        sa.CheckConstraint(
            "(kind = 'attachment' AND owner_user_id IS NOT NULL AND conversation_id IS NOT NULL)"
            " OR (kind = 'knowledge_base' AND owner_user_id IS NULL AND conversation_id IS NULL)",
            name="ck_documents_scope",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["replaces_document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_documents_kb_sha256",
        "documents",
        ["organization_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("kind = 'knowledge_base'"),
    )
    op.create_index(
        "uq_documents_attachment_sha256",
        "documents",
        ["conversation_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("kind = 'attachment'"),
    )
    op.create_index(
        "uq_documents_pending_replacement",
        "documents",
        ["replaces_document_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'processing')"),
    )
    op.create_index("ix_documents_queue", "documents", ["status", "priority", "available_at", "created_at"])
    op.create_index("ix_documents_org_kind_enabled", "documents", ["organization_id", "kind", "enabled"])
    op.create_index(
        "ix_documents_owner", "documents", ["owner_user_id"], postgresql_where=sa.text("kind = 'attachment'")
    )
    op.create_index("ix_documents_replaces", "documents", ["replaces_document_id"])

    op.create_table(
        "document_pages",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_document_pages_document_id", "document_pages", ["document_id"])
    op.execute(
        "CREATE UNIQUE INDEX uq_document_pages_doc_page ON document_pages (document_id, coalesce(page_no, 0))"
    )

    op.create_table(
        "document_chunks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("conversation_id", sa.UUID(), nullable=True),
        sa.Column("owner_user_id", sa.UUID(), nullable=True),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("heading", sa.String(300), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        sa.Column("embedding_model", sa.String(128), nullable=False),
        sa.Column("index_version", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_document_chunks_doc_model", "document_chunks", ["document_id", "embedding_model"])
    op.create_index(
        "ix_document_chunks_conversation",
        "document_chunks",
        ["conversation_id"],
        postgresql_where=sa.text("kind = 'attachment'"),
    )
    # Approximate index for company knowledge only (customer files use exact search; §9.2-9.3).
    op.execute(
        "CREATE INDEX ix_document_chunks_kb_hnsw ON document_chunks "
        "USING hnsw (embedding vector_cosine_ops) WHERE kind = 'knowledge_base'"
    )

    op.create_table(
        "message_sources",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("message_id", sa.UUID(), nullable=False),
        sa.Column("label", sa.String(8), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=True),
        sa.Column("chunk_id", sa.UUID(), nullable=True),
        sa.Column("chunk_ordinal", sa.Integer(), nullable=True),
        sa.Column("index_version", sa.String(64), nullable=True),
        sa.Column("document_title", sa.String(200), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("heading", sa.String(300), nullable=True),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("cited", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.CheckConstraint("kind IN ('knowledge_base', 'attachment')", name="ck_message_sources_kind"),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["chunk_id"], ["document_chunks.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("message_id", "label", name="uq_message_sources_message_label"),
    )
    op.create_index("ix_message_sources_document", "message_sources", ["document_id"])
    op.create_index("ix_message_sources_chunk", "message_sources", ["chunk_id"])

    op.create_table(
        "knowledge_gaps",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("question_masked", sa.String(500), nullable=False),
        sa.Column("question_hash", sa.String(64), nullable=False),
        sa.Column("occurrences", sa.Integer(), nullable=False),
        sa.Column("best_score", sa.Float(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        _ts("first_seen_at"),
        _ts("last_seen_at"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "question_hash", name="uq_knowledge_gaps_hash"),
    )

    op.add_column("llm_calls", sa.Column("retrieval_ms", sa.Integer(), nullable=True))
    op.add_column("llm_calls", sa.Column("evidence_tokens", sa.Integer(), nullable=True))
    op.add_column("llm_calls", sa.Column("sources_count", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("llm_calls", "sources_count")
    op.drop_column("llm_calls", "evidence_tokens")
    op.drop_column("llm_calls", "retrieval_ms")
    op.drop_table("knowledge_gaps")
    op.drop_table("message_sources")
    op.drop_table("document_chunks")
    op.drop_table("document_pages")
    op.drop_table("documents")
    # The vector extension is intentionally left installed.
