"""Retrieval metrics (roadmap §20): Recall@K, MRR and nDCG, computed without an LLM.

A retrieved chunk is **relevant** to a case when it comes from one of the case's expected sources and
contains at least one of its evidence quotes (compared with `match_key`). A case is "found" at rank r
when the first relevant chunk is at rank r.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from app.evaluation.dataset import Case, match_key

KS = (1, 3, 5, 8, 20)
NDCG_K = 10


@dataclass(frozen=True)
class Hit:
    rank: int  # 1-based
    title: str
    text: str
    score: float | None


def covered_quotes(case: Case, hit: Hit) -> set[int]:
    """Indexes of the case's evidence quotes that this chunk contains (empty = not relevant)."""
    if hit.title not in case.expected_sources:
        return set()
    key = match_key(hit.text)
    return {i for i, q in enumerate(case.evidence_keys) if q and q in key}


def first_relevant_rank(case: Case, hits: Sequence[Hit]) -> int | None:
    return next((h.rank for h in hits if covered_quotes(case, h)), None)


def evidence_recall(case: Case, hits: Sequence[Hit], k: int) -> float:
    """Share of the case's evidence quotes found in the top k chunks."""
    if not case.evidence_keys:
        return 0.0
    found: set[int] = set()
    for h in hits:
        if h.rank <= k:
            found |= covered_quotes(case, h)
    return len(found) / len(case.evidence_keys)


def reciprocal_rank(case: Case, hits: Sequence[Hit]) -> float:
    rank = first_relevant_rank(case, hits)
    return 1 / rank if rank else 0.0


def ndcg(case: Case, hits: Sequence[Hit], k: int = NDCG_K) -> float:
    """Binary gain for a chunk that adds a quote not seen higher up; ideal = one quote per top rank."""
    seen: set[int] = set()
    dcg = 0.0
    for h in sorted(hits, key=lambda h: h.rank):
        if h.rank > k:
            break
        new = covered_quotes(case, h) - seen
        if new:
            dcg += 1 / math.log2(h.rank + 1)
            seen |= new
    ideal = sum(1 / math.log2(r + 1) for r in range(1, min(len(case.evidence_keys), k) + 1))
    return dcg / ideal if ideal else 0.0


def doc_hit(case: Case, hits: Sequence[Hit], k: int) -> bool:
    """Document-level: an expected source appears in the top k (whatever the chunk)."""
    return any(h.title in case.expected_sources for h in hits if h.rank <= k)


def mean(values: Sequence[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def percentile(values: Sequence[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(p / 100 * len(ordered)) - 1))]
