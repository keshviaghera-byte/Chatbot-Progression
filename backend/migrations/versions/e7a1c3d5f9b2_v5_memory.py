"""V5 step 1: memories, which memories each reply used, extraction runs, consent, temporary chats

Revision ID: e7a1c3d5f9b2
Revises: d5e2a8c4f7b9
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "e7a1c3d5f9b2"
down_revision: str | Sequence[str] | None = "d5e2a8c4f7b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = ("preference", "profile", "context")
SOURCES = ("explicit", "extracted", "manual", "edited")
STATUSES = ("active", "superseded")
OLD_LLM_KINDS = ("chat", "summary", "rewrite", "eval")


def _ts(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def upgrade() -> None:
    op.add_column("users", sa.Column("memory_enabled", sa.Boolean()))
    op.add_column("users", sa.Column("memory_decided_at", sa.DateTime(timezone=True)))
    op.add_column(
        "conversations", sa.Column("temporary", sa.Boolean(), nullable=False, server_default=sa.text("false"))
    )
    op.add_column("conversations", sa.Column("memory_through_seq", sa.Integer()))

    op.drop_constraint("ck_llm_calls_kind", "llm_calls", type_="check")
    op.create_check_constraint("ck_llm_calls_kind", "llm_calls", f"kind IN {(*OLD_LLM_KINDS, 'memory')}")

    op.create_table(
        "memories",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "organization_id",
            sa.UUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("key", sa.String(32)),
        sa.Column("text", sa.String(200), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("previous_id", sa.UUID(), sa.ForeignKey("memories.id", ondelete="SET NULL")),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column(
            "source_conversation_id", sa.UUID(), sa.ForeignKey("conversations.id", ondelete="SET NULL")
        ),
        sa.Column("source_message_id", sa.UUID(), sa.ForeignKey("messages.id", ondelete="SET NULL")),
        sa.Column("source_quote", sa.String(200)),
        sa.Column("embedding", Vector(384)),
        sa.Column("embedding_model", sa.String(128)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("superseded_at", sa.DateTime(timezone=True)),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("use_count", sa.Integer(), nullable=False, server_default="0"),
        _ts("created_at"),
        _ts("updated_at"),
        sa.CheckConstraint(f"kind IN {KINDS}", name="ck_memories_kind"),
        sa.CheckConstraint(f"source IN {SOURCES}", name="ck_memories_source"),
        sa.CheckConstraint(f"status IN {STATUSES}", name="ck_memories_status"),
        sa.CheckConstraint("char_length(text) <= 200", name="ck_memories_text_len"),
    )
    op.create_index("ix_memories_user_status", "memories", ["user_id", "status"])
    op.create_index(
        "uq_memories_user_key_active",
        "memories",
        ["user_id", "key"],
        unique=True,
        postgresql_where=sa.text("status = 'active' AND key IS NOT NULL"),
    )
    op.create_table(
        "message_memories",
        sa.Column(
            "message_id", sa.UUID(), sa.ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("memory_id", sa.UUID(), sa.ForeignKey("memories.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("score", sa.Float()),
    )
    op.create_table(
        "memory_extractions",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("proposed", sa.Integer(), nullable=False),
        sa.Column("stored", sa.Integer(), nullable=False),
        sa.Column("dropped", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("tokens", sa.Integer()),
        _ts("created_at"),
    )
    op.create_index("ix_memory_extractions_created", "memory_extractions", ["created_at"])


def downgrade() -> None:
    op.drop_table("memory_extractions")
    op.drop_table("message_memories")
    op.drop_table("memories")
    op.execute("DELETE FROM llm_calls WHERE kind = 'memory'")
    op.drop_constraint("ck_llm_calls_kind", "llm_calls", type_="check")
    op.create_check_constraint("ck_llm_calls_kind", "llm_calls", f"kind IN {OLD_LLM_KINDS}")
    op.drop_column("conversations", "memory_through_seq")
    op.drop_column("conversations", "temporary")
    op.drop_column("users", "memory_decided_at")
    op.drop_column("users", "memory_enabled")
