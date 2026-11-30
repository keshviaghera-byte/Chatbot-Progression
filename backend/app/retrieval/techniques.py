"""What each RAG technique does, what it costs and what it measured (V3.5, Admin → RAG pipeline).

One reviewed place for the text admins read before switching something, so the UI never makes up
numbers. Every measured figure comes from a saved results run (`docs/eval/results/`, imported into the
Evaluations page) on the 122-case Kartivo set; the run is named in `source`. Newer runs an admin starts
from the Evaluations page appear next to these.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Status = Literal["on_by_default", "off_by_default", "rejected_in_v3", "new_in_v35"]
Stage = Literal["query", "search", "rerank", "threshold", "selection"]


@dataclass(frozen=True)
class Measure:
    metric: str
    before: float
    after: float
    note: str = ""


@dataclass(frozen=True)
class Cost:
    latency: str  # added wait before the reply starts
    tokens: str  # extra LLM tokens (Groq quota)
    memory: str
    summary: str  # one line for the card


@dataclass(frozen=True)
class Technique:
    key: str
    name: str
    stage: Stage
    status: Status
    what_it_does: str
    helps_with: str
    watch_out: str
    cost: Cost
    settings: tuple[str, ...]
    measured: tuple[Measure, ...] = ()
    source: str = ""  # results run and write-up the numbers come from
    decision: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["settings"] = list(self.settings)
        d["measured"] = [asdict(m) for m in self.measured]
        return d


CATALOGUE: tuple[Technique, ...] = (
    Technique(
        key="query_rewrite",
        name="Query rewriting (LLM)",
        stage="query",
        status="off_by_default",
        what_it_does=(
            'Before searching, the model turns a follow-up such as "And for laptops?" into a standalone '
            'question ("What is the return window for laptops?") using the last few messages. When it is '
            "off, or the call fails, the V2 rule is used: a message of 5 words or fewer gets the previous "
            "customer message added in front."
        ),
        helps_with='Follow-up questions that leave out the subject ("what about it?", "and for X?").',
        watch_out=(
            "One extra LLM call on every message that has history, so it uses Groq quota and adds a round "
            "trip. Not measured yet on standalone questions asked mid-conversation, where a rewrite could "
            "change the meaning."
        ),
        cost=Cost(
            latency="+0.3–0.8 s per follow-up message (one Groq call)",
            tokens="~180 tokens per follow-up message, counted in the user's daily limit",
            memory="none",
            summary="+1 LLM call (~180 tokens, ~0.5 s) per follow-up",
        ),
        settings=("query_rewrite_enabled", "query_rewrite_history_turns"),
        measured=(
            Measure("hit@5 (follow-ups)", 0.750, 1.000, "8 follow-up cases"),
            Measure("MRR (follow-ups)", 0.528, 0.838),
            Measure("hit@5 (all cases)", 0.902, 0.920),
        ),
        source="20261129-174028-rewrite-llm.json · docs/eval/rewrite.md",
        decision="#65: measured, kept off until the dataset has ~20 multi-turn cases",
    ),
    Technique(
        key="hybrid",
        name="Hybrid search (vector + keyword)",
        stage="search",
        status="on_by_default",
        what_it_does=(
            "Runs two searches and merges them: meaning-based vector search (top N by similarity) and "
            "Postgres full-text keyword search (top N), combined by reciprocal rank fusion. Vector-only "
            "search uses just the first."
        ),
        helps_with='Exact codes, SKUs, abbreviations and names that embeddings blur ("EL-PH-2210").',
        watch_out="Can move a near-identical but wrong passage up for confusable products (1 case of 9).",
        cost=Cost(
            latency="+3 ms",
            tokens="none",
            memory="none (a Postgres index)",
            summary="~free: +3 ms, no tokens",
        ),
        settings=("retrieval_mode", "hybrid_candidates", "rrf_k"),
        measured=(
            Measure("MRR", 0.642, 0.679),
            Measure("hit@1", 0.491, 0.554),
            Measure("hit@5 (exact lookups)", 0.762, 0.857),
            Measure("hit@20", 0.964, 0.991),
        ),
        source="20261129-170811-hybrid.json · docs/eval/hybrid.md",
        decision="#63: adopted and on by default",
    ),
    Technique(
        key="rerank",
        name="Reranking (cross-encoder)",
        stage="rerank",
        status="on_by_default",
        what_it_does=(
            "A small local model (jina-reranker-v1-tiny-en) reads the question together with each of the "
            "top N search results and re-orders them by how well they answer it, so the best passages "
            "fit in the evidence budget."
        ),
        helps_with="Similar rules and confusable products: the right topic was found but the wrong variant "
        "ranked first.",
        watch_out=(
            "It focuses on the single best document, so questions that need two documents can lose the "
            "second one (a bigger evidence budget fixes that). It runs on the CPU: more candidates means "
            "more waiting."
        ),
        cost=Cost(
            latency="+0.45–0.5 s per question for 10 candidates (roughly doubles the wait before the reply)",
            tokens="none (runs locally)",
            memory="~130 MB disk, a few hundred MB RAM (already loaded at startup)",
            summary="+0.5 s per question, no tokens",
        ),
        settings=("rerank_enabled", "rerank_candidates"),
        measured=(
            Measure("Relevant evidence sent (sent_relevant)", 0.741, 0.830),
            Measure("Evidence recall sent (sent_recall)", 0.686, 0.798),
            Measure("hit@5", 0.839, 0.902),
            Measure("Search latency p50 (ms)", 14, 511),
        ),
        source="20261129-173031-hybrid-rerank.json · docs/eval/rerank.md",
        decision="#64: adopted (top 10); owners to accept the +0.5 s",
    ),
    Technique(
        key="threshold",
        name="Relevance threshold",
        stage="threshold",
        status="on_by_default",
        what_it_does=(
            "Passages whose similarity score is below the minimum are never sent to the model. Top K sets "
            "how many search results are considered at all."
        ),
        helps_with="Keeping clearly unrelated text out of the prompt.",
        watch_out=(
            "On the Kartivo set it cannot tell unanswerable questions apart (all 10 had passages above "
            "0.55); declining relies on the prompt rules. Set it too high and real answers are dropped."
        ),
        cost=Cost(latency="none", tokens="none", memory="none", summary="free"),
        settings=("retrieval_top_k", "retrieval_min_score"),
        measured=(Measure("false 'not found' (answerable cases)", 0.0, 0.0, "at 0.55"),),
        source="20261129-164800-baseline-v2-vector.json · docs/embeddings.md",
        decision="#62: threshold kept at 0.55; not a reliable 'not found' signal",
    ),
    Technique(
        key="keyword_rescue",
        name="Keyword rescue for exact lookups",
        stage="threshold",
        status="new_in_v35",
        what_it_does=(
            "A passage that keyword search ranked in its top N is sent even when its similarity score is "
            "under the threshold. Needs hybrid search."
        ),
        helps_with='V3 known gap #1: "How much is EL-PH-2210?" found the right catalogue row by keyword, '
        "but its similarity score was 0.535 < 0.55, so it was dropped.",
        watch_out="Common words can match many passages; keep N small (1–3) and measure before saving.",
        cost=Cost(
            latency="none",
            tokens="up to N more passages may use the evidence budget (no extra calls)",
            memory="none",
            summary="free; may send 1–3 more passages",
        ),
        settings=("keyword_rescue_top_n",),
        measured=(
            Measure("Relevant evidence sent (N = 3)", 0.830, 0.839, "fixes cat-ph-2210-price; no case lost"),
            Measure("Evidence recall sent (N = 3)", 0.798, 0.811),
            Measure("Relevant evidence sent (N = 1)", 0.830, 0.830, "no change"),
        ),
        source="20261130-122735-keyword-rescue-3.json (vs 20261130-062512-v3-final.json)",
        decision="#69: measured, off by default; switch on with N = 3 if you accept it",
    ),
    Technique(
        key="mmr",
        name="MMR diversity",
        stage="selection",
        status="rejected_in_v3",
        what_it_does=(
            "Re-orders the passages so near-copies don't fill the budget: each next passage must be "
            "relevant AND different from those already chosen. 1.0 = off; lower = more diversity."
        ),
        helps_with="Knowledge bases with many near-duplicate passages (FAQ copies of policies).",
        watch_out="Changed nothing on Kartivo after reranking; too low pushes relevant passages out.",
        cost=Cost(latency="< 1 ms", tokens="none", memory="none", summary="free"),
        settings=("mmr_lambda",),
        measured=(Measure("Evidence recall sent (λ 0.7)", 0.798, 0.793),),
        source="docs/eval/selection.md",
        decision="#66: not adopted (no gain); available for other knowledge bases",
    ),
    Technique(
        key="compression",
        name="Evidence compression",
        stage="selection",
        status="rejected_in_v3",
        what_it_does=(
            "Trims each passage to the N sentences sharing the most words with the question, to save "
            "tokens. 0 = send whole passages."
        ),
        helps_with="Saving input tokens when passages are long.",
        watch_out=(
            "Throws away answering sentences that share few words with the question (table rows such as "
            '"Mobiles and laptops | 7 days | Replacement only" for "Can I return my phone?").'
        ),
        cost=Cost(
            latency="< 1 ms",
            tokens="saves ~300 input tokens per message (keep 3)",
            memory="none",
            summary="saves tokens, loses answers",
        ),
        settings=("compression_sentences",),
        measured=(
            Measure("Relevant evidence sent (keep 3)", 0.830, 0.562),
            Measure("Evidence recall sent (keep 3)", 0.798, 0.507),
        ),
        source="docs/eval/selection.md",
        decision="#66: rejected (large regression)",
    ),
    Technique(
        key="budget",
        name="Evidence budget",
        stage="selection",
        status="on_by_default",
        what_it_does=(
            "How many tokens of company-knowledge passages can go into each request. Passages are added in "
            "ranked order until the budget is full."
        ),
        helps_with="Questions that need two documents: a bigger budget lets the second one fit.",
        watch_out=(
            "Every chat request gets bigger. Groq's free tier allows 8,000 tokens per minute, so fewer "
            "messages fit in a minute."
        ),
        cost=Cost(
            latency="slightly longer model reading time",
            tokens="1,200 → 1,600 adds ~370 input tokens on EVERY message",
            memory="none",
            summary="+370 tokens per message at 1,600",
        ),
        settings=("evidence_budget_tokens",),
        measured=(
            Measure("Relevant evidence sent (1,200 → 1,600)", 0.830, 0.866),
            Measure("Evidence recall sent", 0.798, 0.836),
            Measure("Multi-document evidence recall", 0.479, 0.771),
        ),
        source="docs/eval/selection.md",
        decision="#66: 1,600 recommended; owners to decide",
    ),
)


def catalogue() -> list[dict[str, Any]]:
    return [t.to_dict() for t in CATALOGUE]


# Presets admins can evaluate or apply in one click (all values are RuntimeSettings technique fields).
PRESETS: dict[str, dict[str, Any]] = {
    "v2_baseline": {
        "retrieval_mode": "vector",
        "rerank_enabled": False,
        "query_rewrite_enabled": False,
        "keyword_rescue_top_n": 0,
        "mmr_lambda": 1.0,
        "compression_sentences": 0,
        "evidence_budget_tokens": 1200,
    },
    "v3_default": {
        "retrieval_mode": "hybrid",
        "rerank_enabled": True,
        "rerank_candidates": 10,
        "query_rewrite_enabled": False,
        "keyword_rescue_top_n": 0,
        "mmr_lambda": 1.0,
        "compression_sentences": 0,
        "evidence_budget_tokens": 1200,
    },
    "everything_measured_best": {
        "retrieval_mode": "hybrid",
        "rerank_enabled": True,
        "rerank_candidates": 10,
        "query_rewrite_enabled": True,
        "keyword_rescue_top_n": 0,
        "mmr_lambda": 1.0,
        "compression_sentences": 0,
        "evidence_budget_tokens": 1600,
    },
}
PRESET_LABELS = {
    "v2_baseline": "V2 baseline (vector only, no reranker)",
    "v3_default": "V3 default (hybrid + reranker)",
    "everything_measured_best": "Best measured (hybrid + reranker + rewriting + budget 1,600)",
}
