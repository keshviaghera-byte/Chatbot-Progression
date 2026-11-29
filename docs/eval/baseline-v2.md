# Baseline: V2 retrieval on Kartivo (V3 step 2)

Run `results/20261129-164800-baseline-v2-vector.json`, commit `85fb7a0`, 2026-11-29.
Vector search only (bge-small, pgvector HNSW), top_k 8, `retrieval_min_score` 0.55, evidence budget
1,200 tokens, V2's short-follow-up rule. 20 documents, 130 chunks; 122 cases (112 answerable).
No LLM was called.

## Headline numbers

| Metric | Value | Reading |
|---|---|---|
| hit@1 | 0.491 | Half the time the best chunk is ranked first |
| hit@5 | 0.830 | |
| hit@20 | 0.964 | Search **finds** almost everything somewhere in the top 20 |
| recall@20 | 0.960 | |
| MRR | 0.642 | The first relevant chunk is on average around rank 1.5–2 |
| nDCG@10 | 0.669 | |
| doc_hit@5 | 0.964 | The right **document** is nearly always in the top 5 |
| sent_relevant | 0.750 | But only 75% of questions get a relevant chunk **sent to the model** |
| sent_recall | 0.698 | |
| false_not_found | 0.000 | No answerable question falls below the threshold |
| abstain_rate | 0.000 | Every unanswerable question passes the threshold too (decision #62) |
| sent tokens (avg) | 1,064 | |
| latency p50 / p95 | 11.9 / 14.5 ms | Query embedding + search |

**Main finding:** retrieval mostly **finds** the evidence (hit@20 0.96) but **ranks** it too low. Only
the top ~3 chunks fit the 1,200-token budget, so a relevant chunk at rank 4–20 never reaches the model.

## By case type

| Tag | n | hit@5 | MRR | sent_recall | What it suggests |
|---|---|---|---|---|---|
| follow_up | 8 | 0.625 | 0.401 | 0.500 | Weakest: short follow-ups lose their subject → **query rewriting** (step 6) |
| exact_lookup | 21 | 0.762 | 0.733 | 0.738 | Codes like `EL-PH-2210` blur in embeddings → **hybrid search** (step 4) |
| confusable | 9 | 0.778 | 0.711 | 0.667 | Near-identical models → **hybrid** + **reranking** |
| similar_rules | 45 | 0.800 | 0.596 | 0.615 | Right topic, wrong variant ranked first → **reranking** (step 5) |
| duplicate_in_faq | 10 | 0.900 | 0.566 | 0.450 | FAQ copies crowd the budget → **context selection** (step 7) |
| multi_document | 8 | 1.000 | 0.750 | 0.708 | Found, but not all parts sent |
| paraphrase | 33 | 0.879 | 0.665 | 0.773 | Embeddings handle rewording well |

## Worst cases (first look; owners to confirm, checklist B)

| Case | First relevant rank | Likely cause |
|---|---|---|
| follow-same-day-cutoff | not found | "By what time do I need to order?" has no subject; the previous message isn't prepended because the question has 8 words (rule is ≤ 5) |
| sellers-sf-invoice, plus-seller-items, sellers-sf-fashion-plus-window | not found in top 20 | The right document ranks 1st–2nd but a different chunk of it. Possibly also answer keys that should accept another passage; check by hand |
| cat-ph-2210-price ("How much is EL-PH-2210?") | 14 | Exact SKU; the Kartivo Care example mentioning the phone ranks higher |
| delivery-open-box, wallet-max-balance | 16 | FAQ and other documents outrank the policy passage |
| returns-charger-refund | 12 | FAQ chunks rank first |

## What each step must beat

Every later run is compared with this file (`dev.sh eval --compare results/20261129-164800-baseline-v2-vector.json`).
A change is kept only if it improves its target metric without a regression elsewhere (drop > 0.02).
