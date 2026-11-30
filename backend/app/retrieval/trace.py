"""Per-turn retrieval trace (V3 step 3, roadmap §22; decision D9: structured logs, no tracing service).

One dictionary per chat turn, logged with `chat.turn_finished` and linked to `llm_calls` by `request_id`.
It answers "where did this answer go wrong?": what was searched, what came back with which scores, why
candidates were dropped, and what the model was given.

Privacy: no message text. Company-knowledge chunks are identified by document title, chunk id and rank;
customer files only by kind and id (their titles are the customer's).
"""

from __future__ import annotations

from typing import Any

from app.chat.rag import Gathered, Plan
from app.retrieval.search import Candidate, Evidence

TOP_N = 8  # candidates listed per search


def _candidate(c: Candidate) -> dict[str, Any]:
    out: dict[str, Any] = {
        "rank": c.rank,
        "score": c.score,
        "chunk_id": str(c.chunk_id) if c.chunk_id else None,
    }
    if c.rerank_score is not None:
        out["rerank_score"] = c.rerank_score
    if c.vector_rank is not None or c.keyword_rank is not None:  # hybrid: rank in each list
        out["vector_rank"], out["keyword_rank"] = c.vector_rank, c.keyword_rank
    if c.kind == "knowledge_base":
        out["title"] = c.title
    else:
        out["kind"] = c.kind
        out["document_id"] = str(c.document_id)
    return out


def retrieval_trace(
    plan: Plan, gathered: Gathered, evidence: Evidence, *, min_score: float
) -> dict[str, Any]:
    if not plan.searched:
        return {"searched": False, "knowledge_base": plan.kb, "files": plan.files}
    return {
        "searched": True,
        "query": {
            "chars": plan.query_chars,
            "joined_previous_message": plan.query_joined,
            "rewritten": plan.rewrite_ms is not None,
            "rewrite_ms": plan.rewrite_ms,
        },
        "embed_ms": plan.embed_ms,
        "search": {
            "retrieval_ms": gathered.retrieval_ms,
            "kb_returned": len(gathered.kb_candidates),
            "kb_top": [_candidate(c) for c in gathered.kb_candidates[:TOP_N]],
            "attachment_candidates": len(gathered.attachment_candidates),
            "reranker": gathered.reranker,
            "rerank_ms": gathered.rerank_ms,
        },
        "selection": {
            "min_score": min_score,
            "best_kb_score": evidence.best_kb_score,
            "kb_below_threshold": evidence.kb_below_threshold,
            "kb_duplicates_dropped": evidence.kb_duplicates,
            "kb_keyword_rescued": evidence.kb_rescued,
            "dropped_for_budget": evidence.dropped_for_budget,
            "budget_tokens": evidence.budget_tokens,
            "evidence_tokens": evidence.tokens,
            "sent": [
                {"label": s.label, **_candidate(s.candidate), "tokens": s.tokens} for s in evidence.sources
            ],
        },
    }
