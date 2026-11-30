# V3 acceptance review

Each criterion from roadmap §24 was checked on 2026-11-30 against the code at the end of step 9.
Every number comes from a saved results file in `docs/eval/results/` (each records its config, git
commit, dataset hash and knowledge-base hash). Step write-ups are in `docs/eval/`.

**Test set:** Kartivo, a fictional online marketplace: 20 knowledge-base documents (TXT and rendered
PDFs, 131 chunks) and 122 cases (`docs/eval/kartivo/`), including follow-ups, multi-document,
exact-lookup, unanswerable and adversarial questions. 25 of them form the LLM-judge subset.

| # | Criterion (§24) | Status | Evidence |
|---|---|---|---|
| 1 | A repeatable evaluation dataset exists | ✅ Pass | `kartivo/dataset.yaml` (122 cases: question, expected sources, evidence quotes, expected facts, answerable flag, tags), the fact sheet as source of truth, and `kb.py` rebuilding the documents identically. `dataset.validate` runs before every evaluation and in `test_kartivo_dataset_is_valid`. The evaluation uses its own database, `assistant_eval`, wiped on every run |
| 2 | Baseline retrieval and answer quality are measured | ✅ Pass | Retrieval: `eval/baseline-v2.md` (V2 vector search: hit@5 0.830, MRR 0.642). Answers: `eval/answers.md` (faithfulness 0.976, correctness 0.834, abstention 1.000 on the 25-case subset) |
| 3 | Hybrid retrieval can be compared against vector-only | ✅ Pass | `dev.sh eval --mode vector|hybrid`; `eval/hybrid.md`: MRR 0.642 → 0.679, exact lookups hit@5 0.76 → 0.86. Hybrid is now the default (decision #63) |
| 4 | Reranking can be evaluated independently | ✅ Pass | Switchable with `RERANK_MODEL` and harness flags; 3 models benchmarked in `eval/rerank.md`. Adopted jina-reranker-v1-tiny-en top 10: sent_relevant 0.74 → 0.83, +0.45 s (decision #64) |
| 5 | Query rewriting and context compression can be tested | ✅ Pass | `dev.sh eval --query llm|standalone` (`eval/rewrite.md`: follow-ups hit@5 0.75 → 1.00, not switched on, decision #65); `--mmr`, `--compress`, `--budget` (`eval/selection.md`: compression rejected, budget 1,600 recommended, decision #66) |
| 6 | Results are saved with configuration and version information | ✅ Pass | Every results JSON has `run` (label, time, git commit, dirty flag, dataset and KB hashes, complete/stopped) and `config` (retrieval mode, reranker, budget, threshold, models). Answer batches can only be merged when hashes and config match (`test_merge_batches_orders_by_subset_and_reports_missing`) |
| 7 | Regressions can be detected after changes | ✅ Pass | `dev.sh eval --compare latest|FILE` lists metric drops over 0.02 and cases newly lost at hit@5; `--fail-on-regression` exits non-zero. `dev.sh answers --compare` does the same for answer metrics. The final run (`20261130-062512-v3-final.json`) compared with the step 5 run (same config): **no case lost**, identical hit@5, MRR and sent metrics |
| 8 | Representative failures can be traced through the pipeline | ✅ Pass | One `chat.turn_finished` log line per turn with a `trace` (query, embed and search times, top 8 chunks, selection with threshold/drops/sent, LLM status, citations), found by `request_id` (`eval/README.md`). Same steps per case in the results JSON. Step 8 used this to place each weak answer in a layer: generation (2), selection threshold (1), partial multi-document (1) (`eval/answers.md`) |
| 9 | Improvements are supported by measurements, not intuition | ✅ Pass | Every adopted change has a measured before/after and a rollback condition in `docs/decisions.md` (#61–#66); measured ideas that didn't help were rejected (MiniLM rerankers, length-normalised ranking, compression, MMR) or kept off (rewriting) |

**Result: all 9 V3 acceptance criteria pass, subject to the owners' review below.**

## From V2 to V3 (same 122 cases, `docs/eval/results/`)

| Metric | V2 (vector) | Hybrid | Hybrid + reranker (V3 default) |
|---|---|---|---|
| hit@1 | 0.491 | 0.554 | 0.536 |
| hit@5 | 0.830 | 0.839 | **0.902** |
| MRR | 0.642 | 0.679 | **0.699** |
| nDCG@10 | 0.669 | 0.695 | **0.725** |
| Relevant share of what's sent to the model | 0.750 | 0.741 | **0.830** |
| Evidence recall of what's sent | 0.698 | 0.686 | **0.798** |
| Search latency p50 | 12 ms | 14 ms | 511–689 ms |

The reranker costs about half a second per question; the owners still have to confirm that is acceptable.

## Roadmap §20–§23 coverage

| Area | How it is met |
|---|---|
| Retrieval quality (§20) | hit@K, recall@K, MRR, nDCG, document hit, and "what was sent" relevance/recall, overall and per tag |
| Answer quality (§20) | LLM judge: faithfulness, relevancy, correctness, abstention; citation presence/accuracy checked by code |
| Operational quality (§20) | Latency p50/p95, tokens per case and in total, judge parse failures, complete/stopped flag |
| Experiments (§21) | One variable at a time via harness flags; chunking and embedding models were fixed by V2 and not re-tested |
| Observability (§22) | Structured trace per turn. Langfuse not added: the logs answered every question so far (roadmap: "not mandatory") |
| Technologies (§23) | Own scripts instead of Ragas/DeepEval/Promptfoo (options D2/D3 in `learning/v3/v3-advanced-rag-guide.md` §25, still to be confirmed by the owners): no new dependencies; PostgreSQL full-text search; a bundled reranker |

## Known gaps (carried to the next version)

1. **The threshold drops exact lookups found by keyword:** `cat-ph-2210-price`'s right chunk ranked 2nd
   but scored 0.535 < 0.55 and wasn't sent.
2. **The model sometimes says "couldn't find" when the rule was sent** (`returns-phone-change-of-mind`).
3. **The score threshold can't tell unanswerable questions apart** (decision #62); abstention relies on
   the prompt rules, which held in all 3 judged cases (all 10 unanswerable or adversarial cases in the
   dataset have passages above the threshold).
4. **Follow-ups without rewriting** stay weakest (hit@5 0.75); rewriting is measured and ready.
5. **Small judged sample** (25) and the same model as answerer and judge: see `eval/answers.md`.

## What the owners must do to sign off

- [ ] Human review of the fact sheet, documents and answer keys: `kartivo/review-checklist.md` section A.
  (Step 8 found and fixed two answer-key bugs by machine; a human pass is still needed.)
- [ ] Hand-check a sample of judge scores and the worst cases: checklist section B.
- [ ] Accept or reject the reranker's +0.45 s (decision #64).
- [ ] Decide on the evidence budget 1,600 (Admin → Settings, decision #66).
- [ ] Set a **Support contact** in Admin → Settings (otherwise answers end with a bare "our support team").
