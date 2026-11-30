"""Search playground and knowledge-gap log for admins (docs/v2-architecture.md §11.3, §11.7)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

import anyio
from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.admin.audit import record
from app.admin.ids import DEFAULT_ORG_ID
from app.admin.runtime import technique_config
from app.api.deps import AdminUser, DbSession, Runtime
from app.chat.rag import Gathered, apply_reranker, retrieval_unavailable
from app.core.errors import AppError
from app.db.models import KnowledgeGap
from app.retrieval import search

router = APIRouter()


class SearchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=2000)


class SearchHit(BaseModel):
    rank: int
    label: str | None  # the [S#] the bot would use, when it would be included
    title: str
    page_start: int | None
    page_end: int | None
    heading: str | None
    text: str
    score: float
    passes_threshold: bool
    included: bool
    # V3.5: where the hit came from, so admins can see each technique at work.
    vector_rank: int | None = None
    keyword_rank: int | None = None
    rerank_score: float | None = None


class SearchOut(BaseModel):
    query: str
    min_score: float
    evidence_budget_tokens: int
    hits: list[SearchHit]
    techniques: dict[str, Any] = {}
    reranker: str | None = None
    rerank_ms: int | None = None


@router.post("/search", response_model=SearchOut)
async def playground(
    body: SearchIn, request: Request, admin: AdminUser, db: DbSession, runtime: Runtime
) -> SearchOut:
    """What the bot would retrieve from the knowledge base for this question. No LLM call, no quota."""
    request.app.state.playground_limiter.check(f"search:{admin.id}", "Too many searches. Please wait.")
    embedder = request.app.state.embedder
    if embedder is None:
        raise retrieval_unavailable()
    try:
        vec = await anyio.to_thread.run_sync(embedder.embed_query, body.query)
    except Exception:
        raise retrieval_unavailable() from None
    reranker = request.app.state.reranker if runtime.rerank_enabled else None
    k = max(runtime.retrieval_top_k, runtime.rerank_candidates) if reranker else runtime.retrieval_top_k
    candidates = await search.search_knowledge_base(
        db,
        organization_id=DEFAULT_ORG_ID,
        query_vec=vec,
        model=embedder.name,
        k=k,
        mode=runtime.retrieval_mode,
        query_text=body.query,
        candidates=runtime.hybrid_candidates,
        rrf_k=runtime.rrf_k,
    )
    rerank_ms = None
    if reranker is not None and candidates:
        gathered = Gathered(kb_candidates=candidates)
        candidates = await apply_reranker(gathered, reranker, body.query, runtime.rerank_candidates)
        rerank_ms = gathered.rerank_ms
    candidates = candidates[: runtime.retrieval_top_k]
    evidence = search.select_evidence(
        attachment_candidates=[],
        kb_candidates=candidates,
        runtime=runtime,
        available_tokens=runtime.evidence_budget_tokens,
        query=body.query,
    )
    labels = {s.candidate.chunk_id: s.label for s in evidence.sources}
    return SearchOut(
        query=body.query,
        min_score=runtime.retrieval_min_score,
        evidence_budget_tokens=runtime.evidence_budget_tokens,
        hits=[
            SearchHit(
                rank=c.rank or i + 1,
                label=labels.get(c.chunk_id),
                title=c.title,
                page_start=c.page_start,
                page_end=c.page_end,
                heading=c.heading,
                text=c.text,
                score=c.score or 0.0,
                passes_threshold=(c.score or 0) >= runtime.retrieval_min_score,
                included=c.chunk_id in labels,
                vector_rank=c.vector_rank,
                keyword_rank=c.keyword_rank,
                rerank_score=c.rerank_score,
            )
            for i, c in enumerate(candidates)
        ],
        techniques=technique_config(runtime),
        reranker=getattr(reranker, "name", None),
        rerank_ms=rerank_ms,
    )


class GapOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    question_masked: str
    occurrences: int
    best_score: float | None
    status: str
    first_seen_at: datetime
    last_seen_at: datetime


class GapPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["open", "resolved"]


@router.get("/knowledge-gaps", response_model=list[GapOut])
async def list_gaps(
    _: AdminUser,
    db: DbSession,
    status_filter: Annotated[Literal["open", "resolved"] | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[GapOut]:
    stmt = select(KnowledgeGap).order_by(KnowledgeGap.occurrences.desc(), KnowledgeGap.last_seen_at.desc())
    if status_filter:
        stmt = stmt.where(KnowledgeGap.status == status_filter)
    return [GapOut.model_validate(g) for g in await db.scalars(stmt.limit(limit))]


async def _gap(db, gap_id: uuid.UUID) -> KnowledgeGap:
    gap = await db.get(KnowledgeGap, gap_id)
    if gap is None:
        raise AppError("not_found", "Entry not found.", status_code=404)
    return gap


@router.patch("/knowledge-gaps/{gap_id}", response_model=GapOut)
async def update_gap(gap_id: uuid.UUID, body: GapPatch, admin: AdminUser, db: DbSession) -> GapOut:
    gap = await _gap(db, gap_id)
    gap.status = body.status
    if body.status == "resolved":
        await record(db, "gap.resolve", admin.id, "knowledge_gap", gap.id)
    await db.commit()
    await db.refresh(gap)
    return GapOut.model_validate(gap)


@router.delete("/knowledge-gaps/{gap_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_gap(gap_id: uuid.UUID, admin: AdminUser, db: DbSession) -> Response:
    gap = await _gap(db, gap_id)
    await db.delete(gap)
    await record(db, "gap.delete", admin.id, "knowledge_gap", gap_id)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
