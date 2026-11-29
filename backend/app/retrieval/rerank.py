"""Cross-encoder reranking (V3 step 5, roadmap §19.2, decision D6: a small local model, adopted only if
measured to be worth it).

Search returns a broad candidate list quickly; a cross-encoder then reads the question and each candidate
**together** and re-sorts them. Candidates keep their cosine `score` (the threshold still compares it);
the reranker's score is added as `rerank_score` and decides the order.
"""

from __future__ import annotations

import time
from dataclasses import replace

from app.retrieval.search import Candidate


class CrossEncoderReranker:
    def __init__(self, model: str, *, cache_dir: str | None = None, threads: int | None = None) -> None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder  # heavy import, only when enabled

        self.name = model
        started = time.perf_counter()
        self._model = TextCrossEncoder(model, cache_dir=cache_dir, threads=threads)
        self.load_s = round(time.perf_counter() - started, 2)

    def rerank(self, query: str, candidates: list[Candidate]) -> list[Candidate]:
        if len(candidates) < 2:
            return list(candidates)
        texts = [f"{c.heading}\n{c.text}" if c.heading else c.text for c in candidates]
        scores = list(self._model.rerank(query, texts))
        order = sorted(range(len(candidates)), key=lambda i: scores[i], reverse=True)
        return [
            replace(candidates[i], rank=new_rank, rerank_score=round(float(scores[i]), 4))
            for new_rank, i in enumerate(order, start=1)
        ]
