"""Rule-based context selection and compression (V3 step 7, roadmap §19.4, decision D8: no LLM).

Two optional steps for company-knowledge candidates, applied inside `select_evidence`:

- **MMR ordering**: walk the candidates by relevance but penalise ones that repeat what is already
  chosen, so a second document can make it into the small budget.
- **Compression**: keep only the sentences of a chunk that share the most words with the question
  (in their original order), so more chunks fit the budget. The heading and the source stay.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # search.py imports this module
    from app.retrieval.search import Candidate

_WORD = re.compile(r"[a-z0-9][a-z0-9-]*")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
STOPWORDS = frozenset(
    "a an and are as at be but by can do does for from how i if in is it its me my of on or our so "
    "that the their them there they this to was what when where which who why will with you your "
    "kartivo".split()
)


def content_words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if len(w) > 1 and w not in STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def mmr_order(candidates: list[Candidate], lam: float) -> list[Candidate]:
    """Maximal marginal relevance over the given order (relevance = position, similarity = word overlap)."""
    if lam >= 1 or len(candidates) < 3:
        return list(candidates)
    n = len(candidates)
    relevance = {id(c): 1 - i / n for i, c in enumerate(candidates)}
    words = {id(c): content_words(c.text) for c in candidates}
    remaining, chosen = list(candidates), []
    while remaining:
        best = max(
            remaining,
            key=lambda c: (
                lam * relevance[id(c)]
                - (1 - lam) * max((_jaccard(words[id(c)], words[id(s)]) for s in chosen), default=0.0)
            ),
        )
        chosen.append(best)
        remaining.remove(best)
    return chosen


def compress(candidate: Candidate, query: str, keep: int) -> Candidate:
    """The `keep` sentences sharing most words with the query, in order; unchanged if already short."""
    sentences = [s.strip() for s in _SENTENCE.split(candidate.text) if s.strip()]
    if keep <= 0 or len(sentences) <= keep:
        return candidate
    q = content_words(query)
    scored = [(len(content_words(s) & q), -i) for i, s in enumerate(sentences)]
    if not any(score for score, _ in scored):
        return candidate  # no word in common: don't guess, keep the chunk whole
    top = sorted(range(len(sentences)), key=lambda i: scored[i], reverse=True)[:keep]
    return replace(candidate, text=" … ".join(sentences[i] for i in sorted(top)))
