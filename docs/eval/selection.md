# Context selection and compression (V3 step 7)

Compared with `results/20261129-173031-hybrid-rerank.json` (hybrid + reranker; V2 selection: threshold
0.55, drop near-duplicates over 90% word overlap, fill the 1,200-token budget in rank order).
Decision D8: rule-based only, no LLM. Code: `app/retrieval/selection.py`, company knowledge only.

## Results

| Variant | sent_relevant | sent_recall | Tokens sent (avg) | multi_document sent_recall |
|---|---|---|---|---|
| **current** (dedupe + budget) | 0.830 | 0.798 | 1,073 | 0.479 |
| MMR diversity, λ = 0.7 | 0.830 | 0.793 | 1,072 | 0.479 |
| Compression, keep 3 sentences | 0.562 ⚠️ | 0.507 ⚠️ | 704 | 0.479 |
| Compression, keep 5 sentences | 0.670 ⚠️ | 0.601 ⚠️ | 968 | 0.667 |
| Evidence budget 1,600 tokens | **0.866** | **0.836** | 1,443 | **0.771** |

⚠️ = regression beyond 0.02.

- **Compression** (keep the sentences sharing most words with the question) saves tokens but throws
  away the answering sentence: rules and table rows such as "Mobiles and laptops | 7 days |
  Replacement only" share few words with "Can I return my phone?". Rejected.
- **MMR** changes nothing here: after reranking, the top chunks are rarely near-copies of each other,
  and V2's duplicate filter already removes exact repeats. Rejected.
- **A bigger budget** is what fixes the multi-document gap left by reranking (0.48 → 0.77), because a
  second document's chunk then fits. It costs ~370 more input tokens on **every** chat request.

## Decision

**Neither MMR nor compression adopted** (decision #66). Both stay available and off
(`SELECTION_MMR_LAMBDA=1.0`, `EVIDENCE_COMPRESSION_SENTENCES=0`; harness `--mmr`, `--compress`) so they
can be re-tested, e.g. with a semantic sentence scorer instead of word overlap.

**Recommendation for the owners:** raise the evidence budget to 1,600 tokens in **Admin → Settings**
(`evidence_budget_tokens`, no code change) if the extra ~370 tokens per request are acceptable within
Groq's 8,000 tokens per minute (a ~4,000-token request becomes ~4,400). Measure it with
`./scripts/dev.sh eval --budget 1600 --compare latest`.
