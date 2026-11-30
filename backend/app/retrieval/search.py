"""Scoped search and evidence selection (docs/v2-architecture.md §9).

Company knowledge: HNSW with iterative scan (pgvector ≥ 0.8), so filtering can't silently return fewer
than k rows. Customer files: exact search over one chat's chunks (or their whole pages when small).
The access filter is always part of the same SQL query as the vector search (O15, S1).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.runtime import RuntimeSettings
from app.conversations.tokens import estimate_text_tokens
from app.db.models import Document, DocumentChunk, DocumentPage
from app.retrieval.prompt import SourceBlock, render_source

EXCERPT_MAX = 1500


@dataclass
class Candidate:
    kind: str
    document_id: uuid.UUID
    title: str
    text: str
    page_start: int | None
    page_end: int | None
    heading: str | None = None
    chunk_id: uuid.UUID | None = None
    ordinal: int | None = None
    index_version: str | None = None
    score: float | None = None  # cosine similarity, in every mode (the threshold compares this)
    rank: int | None = None
    # Hybrid mode: the chunk's rank in each list before fusion (None = not in that list).
    vector_rank: int | None = None
    keyword_rank: int | None = None
    rerank_score: float | None = None  # set when a reranker re-sorted the list (app/retrieval/rerank.py)


@dataclass
class Selected:
    label: str
    candidate: Candidate
    tokens: int

    def block(self) -> SourceBlock:
        c = self.candidate
        return SourceBlock(self.label, c.kind, c.title, c.page_start, c.page_end, c.text)


@dataclass
class Evidence:
    sources: list[Selected] = field(default_factory=list)
    searched: bool = False
    relevant_tokens: int = 0  # all relevant evidence before fitting it into the budget
    notes: list[str] = field(default_factory=list)  # e.g. "file X is still being processed"
    best_kb_score: float | None = None
    kb_hits: int = 0
    att_hits: int = 0
    # Why candidates didn't make it (traced per turn, V3 step 3).
    kb_below_threshold: int = 0
    kb_duplicates: int = 0
    kb_rescued: int = 0  # below the threshold but passed by keyword rescue (V3.5)
    dropped_for_budget: int = 0
    budget_tokens: int = 0

    @property
    def tokens(self) -> int:
        return sum(s.tokens for s in self.sources)


def vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.7f}" for v in vec) + "]"


# ------------------------------------------------------------------------ availability


async def kb_available(db: AsyncSession, *, organization_id: uuid.UUID, model: str) -> bool:
    stmt = (
        select(DocumentChunk.id)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(
            DocumentChunk.kind == "knowledge_base",
            DocumentChunk.organization_id == organization_id,
            DocumentChunk.embedding_model == model,
            Document.enabled.is_(True),
            Document.indexed_at.is_not(None),
        )
        .limit(1)
    )
    return (await db.scalar(stmt)) is not None


@dataclass
class ChatFiles:
    ready: list[Document]
    pending: list[Document]  # never indexed yet and still queued/processing


async def chat_files(db: AsyncSession, *, owner_user_id: uuid.UUID, conversation_id: uuid.UUID) -> ChatFiles:
    docs = list(
        await db.scalars(
            select(Document)
            .where(
                Document.kind == "attachment",
                Document.owner_user_id == owner_user_id,
                Document.conversation_id == conversation_id,
            )
            .order_by(Document.created_at)
        )
    )
    ready = [d for d in docs if d.indexed_at is not None]
    pending = [d for d in docs if d.indexed_at is None and d.status in ("queued", "processing")]
    return ChatFiles(ready, pending)


def blocking_files(files: ChatFiles, wait_max_s: int) -> list[Document]:
    """Files still processing within the wait window block sending (§7.4); older ones don't."""
    now = datetime.now(UTC)
    return [d for d in files.pending if (now - d.created_at).total_seconds() < wait_max_s]


# ------------------------------------------------------------------------ search


async def search_knowledge_base(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    query_vec: list[float],
    model: str,
    k: int,
    mode: str = "vector",
    query_text: str | None = None,
    candidates: int = 20,
    rrf_k: int = 60,
) -> list[Candidate]:
    await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    await db.execute(text("SET LOCAL hnsw.ef_search = 100"))
    if mode == "hybrid" and query_text and query_text.strip():
        return await _hybrid_knowledge_base(
            db,
            organization_id=organization_id,
            query_vec=query_vec,
            model=model,
            k=k,
            query_text=query_text,
            candidates=max(candidates, k),
            rrf_k=rrf_k,
        )
    rows = await db.execute(
        text(
            """
            WITH candidates AS MATERIALIZED (
              SELECT c.id, c.document_id, c.ordinal, c.page_start, c.page_end, c.heading, c.text,
                     c.index_version, d.title, c.embedding <=> CAST(:q AS vector) AS distance
              FROM document_chunks c JOIN documents d ON d.id = c.document_id
              WHERE c.kind = 'knowledge_base' AND c.organization_id = :org
                AND d.enabled AND d.indexed_at IS NOT NULL AND c.embedding_model = :model
              ORDER BY distance LIMIT :k)
            SELECT * FROM candidates ORDER BY distance
            """
        ),
        {"q": vector_literal(query_vec), "org": organization_id, "model": model, "k": k},
    )
    return [
        Candidate(
            kind="knowledge_base",
            document_id=r.document_id,
            title=r.title,
            text=r.text,
            page_start=r.page_start,
            page_end=r.page_end,
            heading=r.heading,
            chunk_id=r.id,
            ordinal=r.ordinal,
            index_version=r.index_version,
            score=round(1 - float(r.distance), 4),
            rank=i + 1,
        )
        for i, r in enumerate(rows)
    ]


async def search_attachments(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    query_vec: list[float],
    model: str,
    k: int,
    exclude_documents: set[uuid.UUID],
) -> list[Candidate]:
    rows = await db.execute(
        text(
            """
            SELECT c.id, c.document_id, c.ordinal, c.page_start, c.page_end, c.heading, c.text,
                   c.index_version, d.title, c.embedding <=> CAST(:q AS vector) AS distance
            FROM document_chunks c JOIN documents d ON d.id = c.document_id
            WHERE c.kind = 'attachment' AND c.organization_id = :org
              AND c.conversation_id = :cid AND c.owner_user_id = :uid AND d.owner_user_id = :uid
              AND d.indexed_at IS NOT NULL AND c.embedding_model = :model
            ORDER BY distance LIMIT :k
            """
        ),
        {
            "q": vector_literal(query_vec),
            "org": organization_id,
            "cid": conversation_id,
            "uid": owner_user_id,
            "model": model,
            "k": k,
        },
    )
    return [
        Candidate(
            kind="attachment",
            document_id=r.document_id,
            title=r.title,
            text=r.text,
            page_start=r.page_start,
            page_end=r.page_end,
            heading=r.heading,
            chunk_id=r.id,
            ordinal=r.ordinal,
            index_version=r.index_version,
            score=round(1 - float(r.distance), 4),
            rank=i + 1,
        )
        for i, r in enumerate(rows)
        if r.document_id not in exclude_documents
    ]


async def inline_pages(
    db: AsyncSession, docs: list[Document], max_tokens: int
) -> tuple[list[Candidate], set[uuid.UUID]]:
    """Small customer files are included whole, one source per page (G38, G39)."""
    out: list[Candidate] = []
    inlined: set[uuid.UUID] = set()
    for doc in docs:
        pages = list(
            await db.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == doc.id)
                .order_by(func.coalesce(DocumentPage.page_no, 0))
            )
        )
        pages = [p for p in pages if p.text.strip()]
        if not pages:
            continue
        cands = [
            Candidate("attachment", doc.id, doc.title, p.text, p.page_no, p.page_no, index_version=None)
            for p in pages
        ]
        if sum(estimate_text_tokens(render_source(_block("S99", c))) for c in cands) <= max_tokens:
            out.extend(cands)
            inlined.add(doc.id)
    return out, inlined


_KB_FILTER = """c.kind = 'knowledge_base' AND c.organization_id = :org
                AND d.enabled AND d.indexed_at IS NOT NULL AND c.embedding_model = :model"""


async def _hybrid_knowledge_base(
    db: AsyncSession,
    *,
    organization_id: uuid.UUID,
    query_vec: list[float],
    model: str,
    k: int,
    query_text: str,
    candidates: int,
    rrf_k: int,
) -> list[Candidate]:
    """Vector top-N and full-text top-N, merged by reciprocal rank fusion (roadmap §19.1, decision D5).

    The keyword query ORs the question's words (plainto_tsquery ANDs them, which a natural question
    would almost never match) but keeps a hyphenated code such as EL-PH-2210 as one phrase. RRF uses
    ranks only, because cosine similarity and ts_rank are on different scales.
    """
    rows = await db.execute(
        text(
            f"""
            WITH vec AS MATERIALIZED (
              SELECT c.id, c.embedding <=> CAST(:q AS vector) AS distance
              FROM document_chunks c JOIN documents d ON d.id = c.document_id
              WHERE {_KB_FILTER}
              ORDER BY distance LIMIT :n),
            query AS (
              SELECT replace(plainto_tsquery('english', :qtext)::text, ' & ', ' | ')::tsquery AS tsq),
            lex AS MATERIALIZED (
              SELECT c.id, ts_rank_cd(c.search_tsv, query.tsq) AS lrank
              FROM document_chunks c JOIN documents d ON d.id = c.document_id CROSS JOIN query
              WHERE {_KB_FILTER} AND numnode(query.tsq) > 0 AND c.search_tsv @@ query.tsq
              ORDER BY lrank DESC, c.id LIMIT :n),
            ranked AS (
              SELECT id, row_number() OVER (ORDER BY distance) AS r_vec, NULL::bigint AS r_lex FROM vec
              UNION ALL
              SELECT id, NULL::bigint, row_number() OVER (ORDER BY lrank DESC, id) FROM lex),
            fused AS (
              SELECT id, min(r_vec) AS r_vec, min(r_lex) AS r_lex,
                     coalesce(1.0 / (:rrf + min(r_vec)), 0) + coalesce(1.0 / (:rrf + min(r_lex)), 0) AS rrf
              FROM ranked GROUP BY id)
            SELECT c.id, c.document_id, c.ordinal, c.page_start, c.page_end, c.heading, c.text,
                   c.index_version, d.title, c.embedding <=> CAST(:q AS vector) AS distance,
                   f.r_vec, f.r_lex
            FROM fused f
            JOIN document_chunks c ON c.id = f.id
            JOIN documents d ON d.id = c.document_id
            ORDER BY f.rrf DESC, distance
            LIMIT :k
            """
        ),
        {
            "q": vector_literal(query_vec),
            "qtext": query_text,
            "org": organization_id,
            "model": model,
            "n": candidates,
            "k": k,
            "rrf": rrf_k,
        },
    )
    return [
        Candidate(
            kind="knowledge_base",
            document_id=r.document_id,
            title=r.title,
            text=r.text,
            page_start=r.page_start,
            page_end=r.page_end,
            heading=r.heading,
            chunk_id=r.id,
            ordinal=r.ordinal,
            index_version=r.index_version,
            score=round(1 - float(r.distance), 4),
            rank=i + 1,
            vector_rank=r.r_vec,
            keyword_rank=r.r_lex,
        )
        for i, r in enumerate(rows)
    ]


def _block(label: str, c: Candidate) -> SourceBlock:
    return SourceBlock(label, c.kind, c.title, c.page_start, c.page_end, c.text)


# ------------------------------------------------------------------------ selection


def _near_duplicate(a: str, b: str) -> bool:
    wa, wb = set(a.lower().split()), set(b.lower().split())
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) > 0.9


def select_evidence(
    *,
    attachment_candidates: list[Candidate],
    kb_candidates: list[Candidate],
    runtime: RuntimeSettings,
    available_tokens: int,
    query: str = "",
    mmr_lambda: float | None = None,
    compression_sentences: int | None = None,
) -> Evidence:
    """Fit whole sources into the evidence budget: customer files first, then company knowledge (§10.2).

    V3 step 7 (app/retrieval/selection.py), company knowledge only and off by default: `mmr_lambda` < 1
    reorders for diversity, `compression_sentences` > 0 trims each chunk to its most query-like sentences.
    Both default to the runtime settings (V3.5). `runtime.keyword_rescue_top_n` > 0 lets a chunk ranked in
    the keyword-search top N pass the score threshold (exact codes the embedding blurs).
    """
    from app.retrieval import selection

    if mmr_lambda is None:
        mmr_lambda = runtime.mmr_lambda
    if compression_sentences is None:
        compression_sentences = runtime.compression_sentences

    ev = Evidence(searched=True)
    cap = max(0, min(runtime.evidence_budget_tokens, available_tokens))
    att_cap = min(runtime.attachment_evidence_tokens, cap)

    def cost(c: Candidate) -> int:
        return estimate_text_tokens(render_source(_block("S99", c))) + 1

    rescue = runtime.keyword_rescue_top_n

    def passes(c: Candidate) -> bool:
        if (c.score or 0) >= runtime.retrieval_min_score:
            return True
        return bool(rescue) and c.keyword_rank is not None and c.keyword_rank <= rescue

    relevant_kb = [c for c in kb_candidates if passes(c)]
    ev.kb_rescued = sum((c.score or 0) < runtime.retrieval_min_score for c in relevant_kb)
    ev.best_kb_score = max((c.score or 0 for c in kb_candidates), default=None)
    deduped: list[Candidate] = []
    for c in relevant_kb:
        if not any(_near_duplicate(c.text, d.text) for d in deduped):
            deduped.append(c)
    kb_dupes = len(relevant_kb) - len(deduped)
    deduped = selection.mmr_order(deduped, mmr_lambda)
    if compression_sentences > 0 and query:
        deduped = [selection.compress(c, query, compression_sentences) for c in deduped]
    ev.relevant_tokens = sum(cost(c) for c in attachment_candidates) + sum(cost(c) for c in deduped)
    ev.att_hits, ev.kb_hits = len(attachment_candidates), len(deduped)
    ev.kb_below_threshold = len(kb_candidates) - len(relevant_kb)
    ev.kb_duplicates = kb_dupes
    ev.budget_tokens = cap

    chosen: list[Candidate] = []
    used = 0
    for c in attachment_candidates:
        t = cost(c)
        if used + t <= att_cap:
            chosen.append(c)
            used += t
    for c in deduped:
        t = cost(c)
        if used + t <= cap:
            chosen.append(c)
            used += t
    ev.sources = [Selected(f"S{i}", c, cost(c)) for i, c in enumerate(chosen, start=1)]
    ev.dropped_for_budget = len(attachment_candidates) + len(deduped) - len(chosen)
    return ev


def excerpt_of(c: Candidate) -> str:
    return c.text[:EXCERPT_MAX]
