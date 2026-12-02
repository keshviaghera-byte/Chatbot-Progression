"""Cross-encoder reranking (V3 step 5, roadmap §19.2, decision D6: a small local model, adopted only if
measured to be worth it).

Search returns a broad candidate list quickly; a cross-encoder then reads the question and each candidate
**together** and re-sorts them. Candidates keep their cosine `score` (the threshold still compares it);
the reranker's score is added as `rerank_score` and decides the order.

V6 step 3 (docs/eval/performance.md, decision #94): the cross-encoder's cost grows with passage length, so
it may read only the first `max_chars` characters of each passage (0 = all); and at most `concurrency`
reranks run at once (0 = no limit), which bounds CPU and memory under load.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

from app.retrieval.search import Candidate


class CrossEncoderReranker:
    def __init__(
        self,
        model: str,
        *,
        cache_dir: str | None = None,
        threads: int | None = None,
        max_chars: int = 0,
        concurrency: int = 0,
    ) -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder  # heavy import, only when enabled

        self.name = model
        self.max_chars = max_chars
        self.concurrency = concurrency
        self._limiter: Any = None
        started = time.perf_counter()
        self._model = TextCrossEncoder(model, cache_dir=cache_dir, threads=threads)
        self.load_s = round(time.perf_counter() - started, 2)

    def passages(self, candidates: list[Candidate]) -> list[str]:
        texts = [f"{c.heading}\n{c.text}" if c.heading else c.text for c in candidates]
        return [t[: self.max_chars] for t in texts] if self.max_chars else texts

    def rerank(self, query: str, candidates: list[Candidate]) -> list[Candidate]:
        if len(candidates) < 2:
            return list(candidates)
        scores = list(self._model.rerank(query, self.passages(candidates)))
        order = sorted(range(len(candidates)), key=lambda i: scores[i], reverse=True)
        return [
            replace(candidates[i], rank=new_rank, rerank_score=round(float(scores[i]), 4))
            for new_rank, i in enumerate(order, start=1)
        ]

    def limiter(self) -> Any:
        """The anyio thread limiter for rerank calls (created on first use, inside the event loop)."""
        if not self.concurrency:
            return None
        if self._limiter is None:
            import anyio

            self._limiter = anyio.CapacityLimiter(self.concurrency)
        return self._limiter
