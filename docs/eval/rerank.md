# Reranking (V3 step 5)

Run `results/20261129-173031-hybrid-rerank.json` (hybrid search + jina-reranker-v1-tiny-en on the top 10)
against `results/20261129-170811-hybrid.json`. Everything else unchanged.

## Benchmark (decision D6: a small local model, adopted only if worth it)

All on top of hybrid search, CPU with 2 threads, reranking the top 20 unless noted. Candidates were the
small, permissively licensed cross-encoders fastembed 0.9.1 offers; `bge-reranker-base` (1 GB) is too
large for the API container's 2 GB limit next to the embedder, and `jina-reranker-v2` is non-commercial.

| Reranker | Size | hit@1 | hit@5 | MRR | sent_relevant | sent_recall | Added latency (p50) |
|---|---|---|---|---|---|---|---|
| none (hybrid) | — | 0.554 | 0.839 | 0.679 | 0.741 | 0.686 | — |
| ms-marco-MiniLM-L-6-v2 | 80 MB | 0.473 ⚠️ | 0.875 | 0.641 ⚠️ | 0.786 | 0.738 | +1.13 s |
| ms-marco-MiniLM-L-12-v2 | 120 MB | 0.500 ⚠️ | 0.893 | 0.666 | 0.786 | 0.751 | +2.25 s |
| jina-reranker-v1-tiny-en | 130 MB | 0.518 ⚠️ | 0.920 | 0.695 | 0.839 | 0.798 | +0.98 s |
| **jina-reranker-v1-tiny-en, top 10** | 130 MB | 0.545 | 0.911 | **0.704** | **0.830** | **0.798** | **+0.45 s** |

⚠️ = regression beyond 0.02. The ms-marco models were trained on short web passages; our chunks are
~350 tokens. Reranking only the top 10 keeps almost all of jina's gain at half the latency, and with no
regression.

## Adopted configuration (production run)

| Metric | Hybrid | Hybrid + rerank (top 10) | Change |
|---|---|---|---|
| hit@1 | 0.554 | 0.536 | −0.018 (under the 0.02 limit) |
| hit@5 | 0.839 | 0.902 | **+0.062** |
| MRR | 0.679 | 0.699 | +0.020 |
| **sent_relevant** | 0.741 | **0.830** | **+0.089** |
| **sent_recall** | 0.686 | **0.798** | **+0.112** |
| latency p50 / p95 | 14 / 18 ms | 511 / 549 ms | +0.5 s |

| Case type | Hybrid hit@5 | + rerank hit@5 | sent_recall |
|---|---|---|---|
| similar_rules (the target) | 0.778 | **0.889** | 0.607 → **0.719** |
| confusable | 0.667 | **0.889** | 0.667 → **0.889** |
| exact_lookup | 0.857 | **0.905** | 0.762 → 0.809 |
| duplicate_in_faq | 0.900 | 0.900 | 0.550 → **0.800** |
| follow_up | 0.750 | 0.750 | 0.625 → 0.750 |
| multi_document | 0.875 | 1.000 | 0.542 → **0.479** ⚠️ |

**What reaches the model** rises from 74% to 83% of questions (sent_relevant), and the share of
needed evidence sent from 69% to 80%: the largest gain in V3 so far. Multi-document questions get
slightly less evidence sent: the reranker concentrates on the single best document, so the second
document's chunk falls out of the ~3-chunk budget (step 7 looks at this).

**Not-found signal:** the reranker's best score does not separate unanswerable questions either (the
best possible cut still misclassifies all 10). Decision #62 stands: abstention relies on the prompt.

## Decision

**Adopted and on by default** (decision #64): `RERANK_MODEL=jinaai/jina-reranker-v1-tiny-en`,
`RERANK_CANDIDATES=10`. Bundled in the image (offline at runtime, like the embedder). On load failure
or a runtime error, chat continues in search order. `RERANK_MODEL=` (empty) turns it off.

**Trade-off for the owners to confirm:** +0.45–0.5 s before the reply starts (Groq's time to first
token is ~0.3–0.6 s, so the wait roughly doubles), +130 MB image, a few hundred MB RAM, in exchange for
+9 points of questions getting relevant evidence.

Try another model: download it once into the cache volume, then
`./scripts/dev.sh eval --rerank <model> --rerank-n 10 --compare latest`.
