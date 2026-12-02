"""Retrieval for one chat turn (docs/v2-architecture.md §9, §10.1–10.2).

Two halves, because the query is embedded BEFORE the conversation row is locked (G47):
- `plan_and_embed` (no lock): decide whether there is anything to search, build the query text, embed it;
- `gather` (under the lock): check customer-file readiness, run the scoped searches, collect candidates.
`select_evidence` then fits whole sources into the token budget while the context is built.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.ids import DEFAULT_ORG_ID
from app.admin.runtime import RuntimeSettings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.db.models import Message
from app.embeddings.base import Embedder
from app.retrieval import search
from app.retrieval.rewrite import Rewrite

# V3.5: (earlier turns as (role, text), latest message) -> a standalone query, or None to fall back.
Rewriter = Callable[[list[tuple[str, str]], str], Awaitable[Rewrite | None]]

log = get_logger(__name__)

SHORT_QUERY_WORDS = 5


def retrieval_unavailable() -> AppError:
    return AppError(
        "retrieval_unavailable",
        "The document search is temporarily unavailable. Please try again in a moment.",
        status_code=503,
        retryable=True,
    )


def attachments_processing(titles: list[str]) -> AppError:
    names = ", ".join(titles[:3])
    return AppError(
        "attachments_processing",
        f"Waiting for {names} to finish processing. Please send your message in a moment.",
        status_code=409,
        retryable=True,
        details={"files": titles},
    )


@dataclass
class Plan:
    searched: bool = False
    kb: bool = False
    files: bool = False
    query_vec: list[float] | None = None
    embed_ms: int = 0
    # Traced (V3 step 3): never the text itself, only its size and whether the previous message was joined.
    query_chars: int = 0
    query_joined: bool = False
    query_text: str = ""  # what was embedded; hybrid search needs the words too (in memory only)
    # V3.5 query rewriting: set when the LLM was asked (rewrite is None if it failed and V2's rule was used).
    rewrite_attempted: bool = False
    rewrite: Rewrite | None = None
    rewrite_ms: int | None = None


@dataclass
class Gathered:
    attachment_candidates: list[search.Candidate] = field(default_factory=list)
    kb_candidates: list[search.Candidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    retrieval_ms: int = 0
    reranker: str | None = None  # V3 step 5: the model that re-sorted kb_candidates, if any
    rerank_ms: int | None = None


async def apply_reranker(out: Gathered, reranker: Any, query: str, n: int) -> list[search.Candidate]:
    """Re-sort the top n company-knowledge candidates with the cross-encoder; never fail the turn."""
    head, rest = out.kb_candidates[:n], out.kb_candidates[n:]
    started = time.perf_counter()
    try:
        limiter = reranker.limiter() if hasattr(reranker, "limiter") else None  # V6: bounded concurrency
        head = await anyio.to_thread.run_sync(reranker.rerank, query, head, limiter=limiter)
    except Exception as exc:
        log.warning("retrieval.rerank_failed", error_type=type(exc).__name__)
        return out.kb_candidates
    out.reranker, out.rerank_ms = reranker.name, round((time.perf_counter() - started) * 1000)
    return head + [replace(c, rank=len(head) + i + 1) for i, c in enumerate(rest)]


async def query_text(db: AsyncSession, conversation_id: uuid.UUID, text: str, before_seq: int | None) -> str:
    """The current message; a very short follow-up gets the previous user message too (§9.1)."""
    if len(text.split()) > SHORT_QUERY_WORDS:
        return text
    stmt = select(Message.content).where(Message.conversation_id == conversation_id, Message.role == "user")
    if before_seq is not None:
        stmt = stmt.where(Message.seq < before_seq)
    previous = await db.scalar(stmt.order_by(Message.seq.desc()).limit(1))
    return f"{previous}\n{text}" if previous else text


async def history_turns(
    db: AsyncSession, conversation_id: uuid.UUID, before_seq: int | None, n: int
) -> list[tuple[str, str]]:
    """The last n completed turns before `before_seq`, oldest first (what the rewriter sees)."""
    stmt = select(Message.role, Message.content).where(
        Message.conversation_id == conversation_id, Message.content != ""
    )
    if before_seq is not None:
        stmt = stmt.where(Message.seq < before_seq)
    rows = (await db.execute(stmt.order_by(Message.seq.desc()).limit(n))).all()
    return [(r.role, r.content) for r in reversed(rows)]


async def plan_and_embed(
    db: AsyncSession,
    *,
    embedder: Embedder | None,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    text: str,
    before_seq: int | None = None,
    rewriter: Rewriter | None = None,
    rewrite_turns: int = 4,
) -> Plan:
    plan = Plan()
    model = embedder.name if embedder else None
    files = await search.chat_files(db, owner_user_id=user_id, conversation_id=conversation_id)
    plan.files = bool(files.ready)
    if model is not None:
        plan.kb = await search.kb_available(db, organization_id=DEFAULT_ORG_ID, model=model)
    elif files.ready or await _any_kb(db):
        raise retrieval_unavailable()  # documents exist but the embedder isn't loaded
    if not (plan.kb or plan.files):
        return plan
    q: str | None = None
    if rewriter is not None:
        turns = await history_turns(db, conversation_id, before_seq, rewrite_turns)
        if turns:  # a first message is already standalone: no LLM call
            plan.rewrite_attempted = True
            plan.rewrite = await rewriter(turns, text)
            if plan.rewrite is not None:
                q, plan.rewrite_ms = plan.rewrite.query, plan.rewrite.ms
            else:
                log.warning("retrieval.rewrite_failed")
    started = time.perf_counter()
    if q is None:
        q = await query_text(db, conversation_id, text, before_seq)
        plan.query_joined = q != text
    plan.query_chars, plan.query_text = len(q), q
    try:
        plan.query_vec = await anyio.to_thread.run_sync(embedder.embed_query, q)  # type: ignore[union-attr]
    except Exception as exc:
        log.warning("retrieval.embed_failed", error_type=type(exc).__name__)
        raise retrieval_unavailable() from None
    plan.embed_ms = round((time.perf_counter() - started) * 1000)
    plan.searched = True
    return plan


async def _any_kb(db: AsyncSession) -> bool:
    from app.db.models import Document

    return (
        await db.scalar(
            select(Document.id)
            .where(Document.kind == "knowledge_base", Document.indexed_at.is_not(None))
            .limit(1)
        )
    ) is not None


@dataclass
class Prefetched:
    """V6 step 3: company-knowledge candidates found (and reranked) before the conversation lock."""

    kb_candidates: list[search.Candidate]
    reranker: str | None
    rerank_ms: int | None
    ms: int


async def prefetch_knowledge(
    db: AsyncSession,
    *,
    plan: Plan,
    embedder: Embedder | None,
    runtime: RuntimeSettings,
    retrieval_mode: str = "vector",
    hybrid_candidates: int = 20,
    rrf_k: int = 60,
    reranker: Any = None,
    rerank_candidates: int = 10,
) -> Prefetched | None:
    """Search the knowledge base, then give the database connection back BEFORE the CPU-heavy rerank.

    Measured in V6 (docs/eval/performance.md): reranking inside the conversation lock kept a pool connection
    for the whole rerank, so under load every connection waited on the reranker and even cheap requests
    queued. The knowledge base is shared and read-only here, so it doesn't need the conversation's lock;
    attachments (which do) are still read under it in `gather`. Callers must have nothing unsaved in `db`.
    """
    if not plan.searched or not plan.kb or plan.query_vec is None or embedder is None:
        return None
    started = time.perf_counter()
    kb = await search.search_knowledge_base(
        db,
        organization_id=DEFAULT_ORG_ID,
        query_vec=plan.query_vec,
        model=embedder.name,
        k=max(runtime.retrieval_top_k, rerank_candidates) if reranker else runtime.retrieval_top_k,
        mode=retrieval_mode,
        query_text=plan.query_text,
        candidates=hybrid_candidates,
        rrf_k=rrf_k,
    )
    await db.commit()  # end the read-only transaction: the connection goes back to the pool
    holder = Gathered(kb_candidates=kb)
    if reranker is not None and kb:
        kb = await apply_reranker(holder, reranker, plan.query_text, rerank_candidates)
    return Prefetched(
        kb_candidates=kb[: runtime.retrieval_top_k],
        reranker=holder.reranker,
        rerank_ms=holder.rerank_ms,
        ms=round((time.perf_counter() - started) * 1000),
    )


async def gather(
    db: AsyncSession,
    *,
    plan: Plan,
    embedder: Embedder | None,
    runtime: RuntimeSettings,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    wait_max_s: int,
    retrieval_mode: str = "vector",
    hybrid_candidates: int = 20,
    rrf_k: int = 60,
    reranker: Any = None,
    rerank_candidates: int = 10,
    prefetched: Prefetched | None = None,
) -> Gathered:
    """Under the conversation lock: readiness rule (§7.4), then the two scoped searches (§9.2–9.3).
    V6: company knowledge normally arrives `prefetched` (searched and reranked before the lock)."""
    out = Gathered()
    files = await search.chat_files(db, owner_user_id=user_id, conversation_id=conversation_id)
    blocking = search.blocking_files(files, wait_max_s)
    if blocking:
        raise attachments_processing([d.title for d in blocking])
    for doc in files.pending:  # waited long enough: answer anyway, and say so
        out.notes.append(
            f"The file {doc.title!r} is still being processed; its contents are not available yet."
        )
    if not plan.searched or plan.query_vec is None or embedder is None:
        return out
    started = time.perf_counter()
    inline, inlined = await search.inline_pages(db, files.ready, runtime.attachment_inline_max_tokens)
    out.attachment_candidates = inline
    if files.ready and len(inlined) < len(files.ready):
        out.attachment_candidates += await search.search_attachments(
            db,
            organization_id=DEFAULT_ORG_ID,
            owner_user_id=user_id,
            conversation_id=conversation_id,
            query_vec=plan.query_vec,
            model=embedder.name,
            k=runtime.retrieval_top_k,
            exclude_documents=inlined,
        )
    if plan.kb and prefetched is not None:
        out.kb_candidates = prefetched.kb_candidates
        out.reranker, out.rerank_ms = prefetched.reranker, prefetched.rerank_ms
    elif plan.kb:
        out.kb_candidates = await search.search_knowledge_base(
            db,
            organization_id=DEFAULT_ORG_ID,
            query_vec=plan.query_vec,
            model=embedder.name,
            k=max(runtime.retrieval_top_k, rerank_candidates) if reranker else runtime.retrieval_top_k,
            mode=retrieval_mode,
            query_text=plan.query_text,
            candidates=hybrid_candidates,
            rrf_k=rrf_k,
        )
        if reranker is not None and out.kb_candidates:
            out.kb_candidates = await apply_reranker(out, reranker, plan.query_text, rerank_candidates)
        out.kb_candidates = out.kb_candidates[: runtime.retrieval_top_k]
    out.retrieval_ms = plan.embed_ms + round((time.perf_counter() - started) * 1000)
    if prefetched is not None:
        out.retrieval_ms += prefetched.ms
    return out
