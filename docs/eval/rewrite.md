# Query rewriting (V3 step 6)

Baseline for this step: `results/20261129-173031-hybrid-rerank.json` (hybrid + reranker, V2's
follow-up rule: prepend the previous user message when the new one has ≤ 5 words).
LLM run: `results/20261129-174028-rewrite-llm.json`.

## Method

Only the 8 follow-up cases have history, so only they are affected.

1. **Upper bound first, for free** (`--query standalone`): search with each case's ideal rewrite.
2. **Real LLM rewriting** (`--query llm`, `app/retrieval/rewrite.py`): `qwen/qwen3.8-27b`, temperature 0,
   max 80 tokens, the last 4 turns as context, instructions to keep the intent and add nothing; falls back
   to the V2 rule if the call fails or the output isn't a usable one-line query.

## Rewrites produced

| Case | Message | LLM rewrite |
|---|---|---|
| follow-returns-laptop | And for laptops? | What is the return window for laptops? |
| follow-plus-sharing | Can I share it with my brother? | Can I share Kartivo Plus Annual with my brother? |
| follow-zyro-nce | Does it come with no cost EMI? | Zyro Note 12 Pro no cost EMI |
| follow-refund-cod | What if I paid in cash? | How long do cash refunds take? |
| follow-adld-price | How much is it for a phone that cost ₹30,000? | ADLD plan price for a phone that cost ₹30,000 |
| follow-same-day-cutoff | By what time do I need to order? | By what time do I need to order for same-day delivery in Pune? |
| follow-slim-fit-size | My chest is 42 inches. Which size … slim fit one? | slim fit men's shirt size for 42 inch chest |
| follow-topic-switch-trade-in | OK. And can I exchange my old phone …? | Can I exchange my old phone when I buy a new one? |

All 8 usable. One shifts wording slightly ("cash" rather than "Cash on Delivery") but still retrieves
the right passage. Total: **1,433 tokens** for 8 rewrites (~180 each).

## Result

| Follow-up cases (n = 8) | V2 rule | Ideal rewrite | **LLM rewrite** |
|---|---|---|---|
| hit@5 | 0.750 | 1.000 | **1.000** |
| MRR | 0.528 | 0.688 | **0.838** |
| sent_recall | 0.750 | 0.750 | **0.875** |

| All cases | V2 rule | LLM rewrite |
|---|---|---|
| hit@5 | 0.902 | 0.920 |
| MRR | 0.699 | 0.720 |
| sent_relevant | 0.830 | 0.839 (+1 case) |

## Decision

**Available and testable, not switched on in chat** (decision #65).

- It works well where it applies: every follow-up found, much better ranking.
- But "rewrite when there is history" means an extra LLM call on almost **every** turn after the first
  (~180 tokens and a Groq round trip each), which is what roadmap §19.3 warns against, for +1 case
  overall on this set.
- The dataset can't yet measure the **harm** side: it has no standalone questions asked mid-conversation
  (which a rewriter might wrongly change) and only 8 follow-ups.

**Revisit when** the dataset has ~20 multi-turn cases including standalone questions with history; then
measure both sides and, if adopted, wire it into `rag.plan_and_embed` with usage recorded in
`llm_calls` (a new `kind`).

Run it: `./scripts/dev.sh eval --query llm --compare latest` (uses ~1.5k Groq tokens).
