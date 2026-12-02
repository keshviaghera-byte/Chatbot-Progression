"""ORM models (V1 schema). See docs/v1-architecture.md §2."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

EMBEDDING_DIM = 384  # BAAI/bge-small-en-v1.5 (docs/v2-architecture.md §8)
DOCUMENT_KINDS = ("knowledge_base", "attachment")
DOCUMENT_STATUSES = ("queued", "processing", "indexed", "failed")
DOCUMENT_STAGES = ("extracting", "cleaning", "chunking", "embedding", "saving")
JOB_KINDS = ("index", "reindex", "model_switch")

MESSAGE_ROLES = ("user", "assistant")
MESSAGE_STATUSES = ("complete", "streaming", "partial", "failed", "cancelled")
MEMBER_ROLES = ("admin", "customer")
# Where a role came from: ADMIN_EMAILS (env), the CLI, an admin in the UI, or self sign-up.
ROLE_SOURCES = ("env", "cli", "admin", "signup")
LLM_CALL_KINDS = ("chat", "summary", "rewrite", "eval", "memory")
# V3.5 evaluations run from the admin panel (app/evaluation/jobs.py).
EVAL_KINDS = ("retrieval", "answers", "tools", "memory")
EVAL_STATUSES = ("queued", "running", "cancelling", "succeeded", "failed", "cancelled")
EVAL_SOURCES = ("admin", "cli", "import")
# V4 tool calls (app/tools/): what happened to each call the model asked for.
TOOL_CALL_STATUSES = (
    "ok",
    "invalid_args",
    "unknown_tool",
    "forbidden",
    "timeout",
    "error",
    "skipped",
    # V4 step 5: a draft/action call waits for the customer's click (docs/v4-plan.md §D). "Expired" is not
    # stored: it is an awaiting call past `expires_at`.
    "awaiting_confirmation",
    "confirmed",
    "rejected",
)
TICKET_STATUSES = ("open", "closed")
# V5 memory (docs/v5-plan.md §A): what a memory is about, where it came from, and its state. "superseded"
# rows are kept 30 days so Undo can restore them, then deleted.
MEMORY_KINDS = ("preference", "profile", "context")
MEMORY_SOURCES = ("explicit", "extracted", "manual", "edited")
MEMORY_STATUSES = ("active", "superseded")
TICKET_TOPICS = ("order", "delivery", "return_refund", "payment", "product", "account", "other")
# V4 demo orders: the statuses of the Kartivo order-tracking guide
# (docs/eval/kartivo/kb/order-tracking-guide.txt).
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
# llm_calls.status for a request refused locally by the daily token limit (no provider call made).
STATUS_LIMIT_REJECTED = "rejected"


class Base(DeclarativeBase):
    pass


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _uuid_pk()
    email: Mapped[str] = mapped_column(CITEXT, unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    # V2: a disabled account can't sign in, and its sessions are deleted (docs/v2-architecture.md §4.1).
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # V5: the customer's memory choice. None = not asked yet (the chat offers it once memory is enabled).
    memory_enabled: Mapped[bool | None] = mapped_column(Boolean)
    memory_decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Loaded with every user (one join), so the role is always current on each request.
    membership: Mapped[Membership | None] = relationship(lazy="joined", uselist=False)

    @property
    def role(self) -> str:
        return self.membership.role if self.membership else "customer"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class Organization(Base):
    """The business. V2 has exactly one row (docs/v2-architecture.md §4.1)."""

    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        CheckConstraint(f"role IN {MEMBER_ROLES}", name="ck_memberships_role"),
        CheckConstraint(f"role_source IN {ROLE_SOURCES}", name="ck_memberships_role_source"),
        Index("ix_memberships_organization_role", "organization_id", "role"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="customer")
    role_source: Mapped[str] = mapped_column(String(16), nullable=False, default="signup")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AppSettings(Base):
    """Runtime settings edited by admins (one row per organization; validated by RuntimeSettings)."""

    __tablename__ = "app_settings"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # Optimistic concurrency: a save must send the version it read.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class RequestMetric(Base):
    """V6 (decision #93): one row per API request: route template, status and duration. Nothing else: no
    user, no query string, no body. Written in batches by app/core/metrics.py and kept for a few days."""

    __tablename__ = "request_metrics"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    route: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)


class AuditEvent(Base):
    """Who did what in the admin area. Never contains document text or customer content."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_org_created", "organization_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    request_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    # sha256 of the random cookie token; the raw token is never stored.
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_user_updated", "user_id", "updated_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="New conversation")
    system_prompt: Mapped[str | None] = mapped_column(Text)
    # Resolved model settings: {"model", "temperature", "max_tokens"}
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    summary: Mapped[str | None] = mapped_column(Text)
    summary_through_seq: Mapped[int | None] = mapped_column(Integer)
    # V5: a temporary chat never reads or writes memory; memory extraction has read the customer's
    # messages up to this seq.
    temporary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    memory_through_seq: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_messages_conversation_seq"),
        UniqueConstraint("conversation_id", "client_message_id", name="uq_messages_conversation_client_id"),
        CheckConstraint(f"role IN {MESSAGE_ROLES}", name="ck_messages_role"),
        CheckConstraint(f"status IN {MESSAGE_STATUSES}", name="ck_messages_status"),
        # At most one assistant reply generating per conversation (duplicate-submit guard).
        Index(
            "uq_messages_one_streaming_per_conversation",
            "conversation_id",
            unique=True,
            postgresql_where=text("status = 'streaming'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="complete")
    client_message_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reply_to_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    error_code: Mapped[str | None] = mapped_column(String(64))
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class LlmCall(Base):
    """Usage accounting: one row per generation attempt sequence (roadmap §6.6)."""

    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_user_created", "user_id", "created_at"),
        CheckConstraint(f"kind IN {LLM_CALL_KINDS}", name="ck_llm_calls_kind"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    estimated_input_tokens: Mapped[int | None] = mapped_column(Integer)
    usage_source: Mapped[str] = mapped_column(String(16), nullable=False, default="provider")
    ttft_ms: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))
    request_id: Mapped[str | None] = mapped_column(String(64))
    # V2: what the call was for (usage dashboard and daily limit, docs/v2-architecture.md §5.1).
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="chat", server_default="chat")
    # V2 retrieval accounting (docs/v2-architecture.md §5.1, §10.6).
    retrieval_ms: Mapped[int | None] = mapped_column(Integer)
    evidence_tokens: Mapped[int | None] = mapped_column(Integer)
    sources_count: Mapped[int | None] = mapped_column(Integer)
    # V6 routing and version records (decision #92): `model` is the model that answered; `requested_model`
    # the one asked for; `route` primary/fallback; `task` what the call was for (chat, summary, rewrite,
    # memory_extract); `prompt_version` a hash of the fixed instructions (app/core/versions.py).
    requested_model: Mapped[str | None] = mapped_column(String(128))
    task: Mapped[str | None] = mapped_column(String(24))
    route: Mapped[str | None] = mapped_column(String(16))
    prompt_version: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = _created_at()


# ---------------------------------------------------------------------------- V2 documents (§5.1)


class Document(Base):
    """An uploaded file: a company knowledge-base document or a customer's chat attachment.

    `status` is the job state; `indexed_at` says whether the document has a live index. Search filters
    on `indexed_at`, so a re-index (or a failed one) keeps the previous chunks answering.
    """

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(f"kind IN {DOCUMENT_KINDS}", name="ck_documents_kind"),
        CheckConstraint(f"status IN {DOCUMENT_STATUSES}", name="ck_documents_status"),
        CheckConstraint(f"job_kind IN {JOB_KINDS}", name="ck_documents_job_kind"),
        CheckConstraint("octet_length(sha256) = 32", name="ck_documents_sha256_len"),
        CheckConstraint(
            "(kind = 'attachment' AND owner_user_id IS NOT NULL AND conversation_id IS NOT NULL)"
            " OR (kind = 'knowledge_base' AND owner_user_id IS NULL AND conversation_id IS NULL)",
            name="ck_documents_scope",
        ),
        Index(
            "uq_documents_kb_sha256",
            "organization_id",
            "sha256",
            unique=True,
            postgresql_where=text("kind = 'knowledge_base'"),
        ),
        Index(
            "uq_documents_attachment_sha256",
            "conversation_id",
            "sha256",
            unique=True,
            postgresql_where=text("kind = 'attachment'"),
        ),
        Index(
            "uq_documents_pending_replacement",
            "replaces_document_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'processing')"),
        ),
        Index("ix_documents_queue", "status", "priority", "available_at", "created_at"),
        Index("ix_documents_org_kind_enabled", "organization_id", "kind", "enabled"),
        Index("ix_documents_owner", "owner_user_id", postgresql_where=text("kind = 'attachment'")),
        Index("ix_documents_replaces", "replaces_document_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    filename: Mapped[str] = mapped_column(String(200), nullable=False)
    media_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(128), nullable=False)
    category: Mapped[str | None] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    replaces_document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    stage: Mapped[str | None] = mapped_column(String(16))
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    claim_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    run_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    job_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="index")
    error_code: Mapped[str | None] = mapped_column(String(64))
    warnings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    page_count: Mapped[int | None] = mapped_column(Integer)
    char_count: Mapped[int | None] = mapped_column(Integer)
    chunk_count: Mapped[int | None] = mapped_column(Integer)
    index_config: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DocumentPage(Base):
    """Cleaned text of one page (page_no is null for TXT/MD). Used for the admin preview and for
    including small customer files whole."""

    __tablename__ = "document_pages"
    __table_args__ = (
        Index("uq_document_pages_doc_page", "document_id", text("coalesce(page_no, 0)"), unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    page_no: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text, nullable=False)


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        Index("ix_document_chunks_doc_model", "document_id", "embedding_model"),
        Index(
            "ix_document_chunks_conversation", "conversation_id", postgresql_where=text("kind = 'attachment'")
        ),
        Index(
            "ix_document_chunks_kb_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_where=text("kind = 'knowledge_base'"),
        ),
        Index(
            "ix_document_chunks_kb_tsv",
            "search_tsv",
            postgresql_using="gin",
            postgresql_where=text("kind = 'knowledge_base'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    # Copied from the document so the access filter runs in the same query as the vector search.
    organization_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    heading: Mapped[str | None] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(128), nullable=False)
    index_version: Mapped[str] = mapped_column(String(64), nullable=False)
    # V3 hybrid search (keyword half): generated by Postgres from heading + text, never written by us.
    search_tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('english'::regconfig, coalesce(heading, '') || ' ' || text)", persisted=True),
    )


class MessageSource(Base):
    """Every passage sent to the model for one reply (score/rank/uncited rows are for V3 evaluation)."""

    __tablename__ = "message_sources"
    __table_args__ = (
        UniqueConstraint("message_id", "label", name="uq_message_sources_message_label"),
        CheckConstraint(f"kind IN {DOCUMENT_KINDS}", name="ck_message_sources_kind"),
        Index("ix_message_sources_document", "document_id"),
        Index("ix_message_sources_chunk", "chunk_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(8), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    chunk_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_chunks.id", ondelete="SET NULL"))
    chunk_ordinal: Mapped[int | None] = mapped_column(Integer)
    index_version: Mapped[str | None] = mapped_column(String(64))
    document_title: Mapped[str] = mapped_column(String(200), nullable=False)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    heading: Mapped[str | None] = mapped_column(String(300))
    excerpt: Mapped[str | None] = mapped_column(Text)
    score: Mapped[float | None] = mapped_column(Float)
    rank: Mapped[int | None] = mapped_column(Integer)
    cited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))


class KnowledgeGap(Base):
    """A question the documents couldn't answer. Anonymised by design: no user, no conversation."""

    __tablename__ = "knowledge_gaps"
    __table_args__ = (UniqueConstraint("organization_id", "question_hash", name="uq_knowledge_gaps_hash"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    question_masked: Mapped[str] = mapped_column(String(500), nullable=False)
    question_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    occurrences: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    best_score: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    first_seen_at: Mapped[datetime] = _created_at()
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EvalDataset(Base):
    """A test set written by admins against the live knowledge base (V3.5). Kartivo is built in, not here."""

    __tablename__ = "eval_datasets"
    __table_args__ = (UniqueConstraint("organization_id", "name", name="uq_eval_datasets_name"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="", server_default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class EvalCase(Base):
    """One question with its answer key; the same fields as docs/eval/kartivo/dataset.yaml."""

    __tablename__ = "eval_cases"
    __table_args__ = (UniqueConstraint("dataset_id", "key", name="uq_eval_cases_key"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answerable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expected_sources: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    evidence: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    expected_facts: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    history: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class EvalRun(Base):
    """One evaluation run: queued by an admin, executed by the eval worker, or imported from a results file.

    `config` holds what was asked for (technique settings, case selection); `result` holds the same document
    the CLI writes to docs/eval/results/ (run, config, index, summary, by_tag, cases).
    """

    __tablename__ = "eval_runs"
    __table_args__ = (
        CheckConstraint(f"kind IN {EVAL_KINDS}", name="ck_eval_runs_kind"),
        CheckConstraint(f"status IN {EVAL_STATUSES}", name="ck_eval_runs_status"),
        CheckConstraint(f"source IN {EVAL_SOURCES}", name="ck_eval_runs_source"),
        Index("ix_eval_runs_created", "created_at"),
        Index("ix_eval_runs_status", "status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="admin")
    # "kartivo" (built in) or the id of an eval_datasets row.
    dataset_key: Mapped[str] = mapped_column(String(64), nullable=False, default="kartivo")
    dataset_name: Mapped[str] = mapped_column(String(100), nullable=False, default="Kartivo")
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    progress: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    estimate: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    tokens_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    imported_from: Mapped[str | None] = mapped_column(String(200), unique=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created_at()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Product(Base):
    """V4 demo product data (docs/v4-plan.md §E): built from the Kartivo catalogues by
    scripts/build_demo_products.py and loaded with `dev.sh demo-data`. Read by the `lookup_product` tool."""

    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("organization_id", "sku", name="uq_products_org_sku"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    sku: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    section: Mapped[str | None] = mapped_column(String(100))
    price_inr: Mapped[int] = mapped_column(Integer, nullable=False)
    fulfilment: Mapped[str] = mapped_column(String(32), nullable=False)
    seller: Mapped[str | None] = mapped_column(String(100))
    warranty: Mapped[str] = mapped_column(String(200), nullable=False)
    no_cost_emi: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Order(Base):
    """V4 demo order (docs/v4-plan.md §E), read by the `get_order_status` tool: only its owner ever sees it.

    `items` is a snapshot at order time: [{sku, name, quantity, price_inr, fulfilment}]."""

    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("organization_id", "order_number", name="uq_orders_org_number"),
        CheckConstraint(f"status IN {ORDER_STATUSES}", name="ck_orders_status"),
        Index("ix_orders_user_placed", "user_id", "placed_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    order_number: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expected_delivery: Mapped[date | None] = mapped_column(Date)
    delivered_on: Mapped[date | None] = mapped_column(Date)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    total_inr: Mapped[int] = mapped_column(Integer, nullable=False)
    payment_method: Mapped[str] = mapped_column(String(32), nullable=False)
    awb: Mapped[str | None] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="demo")
    created_at: Mapped[datetime] = _created_at()


class ToolCallRecord(Base):
    """One tool call the model asked for in a chat turn, and what the backend did with it (§30.7).

    `arguments` are the validated arguments, or `{"_raw": "..."}` (cut) when they could not be parsed.
    Deleted when the conversation is deleted (soft delete erases them, like file excerpts).
    """

    __tablename__ = "tool_calls"
    __table_args__ = (
        CheckConstraint(f"status IN {TOOL_CALL_STATUSES}", name="ck_tool_calls_status"),
        Index("ix_tool_calls_created", "created_at"),
        Index("ix_tool_calls_tool_created", "tool", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    call_id: Mapped[str] = mapped_column(String(128), nullable=False)
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    # Order of the call within its step (the model's order; rows of one reply share created_at).
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()
    # V4 step 5, for calls that need the customer's confirmation: until when, and when it was decided.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SupportTicket(Base):
    """V4 step 5: a support ticket, created only when the customer confirms the assistant's draft.

    `action_id` (unique) is the confirmed tool call: one confirmation can never create two tickets.
    Shown to admins in Admin -> Tickets as `TKT-` + the zero-padded `number`."""

    __tablename__ = "support_tickets"
    __table_args__ = (
        CheckConstraint(f"status IN {TICKET_STATUSES}", name="ck_support_tickets_status"),
        CheckConstraint(f"topic IN {TICKET_TOPICS}", name="ck_support_tickets_topic"),
        Index("ix_support_tickets_status_created", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    number: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True, nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL")
    )
    action_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tool_calls.id", ondelete="SET NULL"), unique=True
    )
    topic: Mapped[str] = mapped_column(String(24), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    order_number: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    @property
    def reference(self) -> str:
        return f"TKT-{self.number:06d}"


class Memory(Base):
    """V5: one thing the assistant remembers about ONE customer (docs/v5-plan.md §A).

    Only its owner ever sees or uses it: every query filters on `user_id`. Single-valued facts have a `key`
    (city, reply_language, …): at most one ACTIVE memory per key and user, so a new value replaces the old
    one (which becomes `superseded`, pointed to by `previous_id`, and is deleted after 30 days).
    `source_quote` is the customer's own words it came from, masked. `embedding` may be NULL or from an
    older embedding model: it is (re)computed when needed."""

    __tablename__ = "memories"
    __table_args__ = (
        CheckConstraint(f"kind IN {MEMORY_KINDS}", name="ck_memories_kind"),
        CheckConstraint(f"source IN {MEMORY_SOURCES}", name="ck_memories_source"),
        CheckConstraint(f"status IN {MEMORY_STATUSES}", name="ck_memories_status"),
        CheckConstraint("char_length(text) <= 200", name="ck_memories_text_len"),
        Index("ix_memories_user_status", "user_id", "status"),
        Index(
            "uq_memories_user_key_active",
            "user_id",
            "key",
            unique=True,
            postgresql_where=text("status = 'active' AND key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    key: Mapped[str | None] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    previous_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("memories.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    source_conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL")
    )
    source_message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL")
    )
    source_quote: Mapped[str | None] = mapped_column(String(200))
    embedding: Mapped[Any | None] = mapped_column(Vector(EMBEDDING_DIM))
    embedding_model: Mapped[str | None] = mapped_column(String(128))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    use_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class MessageMemory(Base):
    """V5: which memories a reply was given (shown as "Used N memories"; deleted with either side)."""

    __tablename__ = "message_memories"

    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    memory_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), primary_key=True
    )
    score: Mapped[float | None] = mapped_column(Float)


class MemoryExtraction(Base):
    """V5: one extraction run, for Admin -> Memory (numbers only: never the text or the quotes)."""

    __tablename__ = "memory_extractions"
    __table_args__ = (Index("ix_memory_extractions_created", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)  # explicit | automatic
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # ok | failed | skipped
    proposed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stored: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dropped: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)  # reason -> count
    tokens: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()
