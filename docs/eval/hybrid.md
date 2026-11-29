# Hybrid search (V3 step 4)

Run `results/20261129-170811-hybrid.json` against the baseline `results/20261129-164800-baseline-v2-vector.json`.
Everything else unchanged (bge-small, top_k 8, threshold 0.55, budget 1,200 tokens).

## What it does

Vector search (top 20 by cosine distance) and Postgres full-text search (top 20 by `ts_rank_cd` on a
generated `tsvector` of heading + text, English configuration) are merged by **reciprocal rank fusion**
(k = 60). The keyword query ORs the question's words and keeps hyphenated codes such as `EL-PH-2210`
together. Each result keeps its cosine score, so the threshold works as before.
`RETRIEVAL_MODE=hybrid|vector`, `HYBRID_CANDIDATES`, `RRF_K`.

## Result

| Metric | Vector (baseline) | Hybrid | Change |
|---|---|---|---|
| hit@1 | 0.491 | 0.554 | **+0.063** |
| hit@5 | 0.830 | 0.839 | +0.009 |
| hit@20 | 0.964 | 0.991 | **+0.027** |
| recall@20 | 0.960 | 0.987 | +0.027 |
| MRR | 0.642 | 0.679 | **+0.037** |
| nDCG@10 | 0.669 | 0.697 | +0.028 |
| doc_hit@5 | 0.964 | 0.946 | −0.018 (under the 0.02 limit) |
| sent_relevant | 0.750 | 0.750 | 0 |
| sent_recall | 0.698 | 0.695 | −0.003 |
| latency p50 | 11.9 ms | 15.4 ms | +3.5 ms |

| Case type | Vector hit@5 | Hybrid hit@5 |
|---|---|---|
| exact_lookup (the target) | 0.762 | **0.857** |
| abbreviation | 0.800 | **0.933** |
| follow_up | 0.625 | **0.750** |
| duplicate_in_faq (recall@5) | 0.600 | **0.850** |
| paraphrase | 0.879 | 0.909 |
| similar_rules | 0.800 | 0.778 |
| confusable | 0.778 | 0.667 (1 case of 9) |
| multi_document | 1.000 | 0.875 (1 case of 8) |

Nine cases newly found in the top 5, eight newly missing (listed in the run's comparison output).

## Rejected variant

Length-normalised keyword ranking (`ts_rank_cd(..., 2)`) was measured once: hit@1 0.527, MRR 0.660,
doc_hit@5 **−0.027 (regression)**, sent_relevant 0.732. Reverted. No further tuning on this test set, to
avoid fitting the 122 questions.

## Decision

**Kept, and made the default** (decision #63): the target (exact lookups) improves clearly, ranking
improves overall, no summary metric regresses beyond 0.02, and the cost is ~3.5 ms. It does **not** yet
change what reaches the model (sent_relevant unchanged): the right chunk is found more often (hit@20
0.99) but still not always ranked into the ~3 chunks that fit the budget. That is the reranker's job
(step 5), which works on exactly this better candidate list.

Run-to-run variation: ties in keyword rank are broken by chunk id, which changes when the evaluation
database is rebuilt, so metrics can move by about ±0.002 between identical runs.

**Owners:** confirm keep (checklist B) and look at the newly missing cases.
