# Evaluation (V3)

Measure retrieval quality on the fictional **Kartivo** knowledge base, compare runs, and catch regressions.
Concepts: `learning/v3/v3-advanced-rag-guide.md`. Decisions: `docs/v3-discussion-notes.md`.

| Path | What |
|---|---|
| `kartivo/fact-sheet.md` | The source of truth for every Kartivo rule |
| `kartivo/kb/` | The 20 knowledge-base documents (the 13 `.md` ones become PDFs at load time) |
| `kartivo/dataset.yaml` | 122 test cases with expected sources, evidence quotes and expected facts |
| `kartivo/judge-subset.yaml`, `judge-rubric.md` | The 25 cases and rules for LLM-judged answer metrics |
| `kartivo/review-checklist.md` | What the owners check by hand |
| `results/` | One JSON file per saved run: scores, per-case details, configuration, git commit |
| `v2-seed.yaml` | The small V2 Acme set (kept for the V2 calibration script) |

## Run

```bash
./scripts/dev.sh eval --label baseline                 # Windows: .\scripts\dev.ps1 eval --label baseline
./scripts/dev.sh eval --label hybrid --compare latest  # compare with the last saved run
./scripts/dev.sh eval --only cod-fee,cod-limit --no-save
```

It takes about a minute and **calls no LLM** (no Groq quota). It wipes and rebuilds only the
`assistant_eval` database; dev and test data are never touched. The dataset is validated first, and the
run stops if an answer key is broken.

## Read the report

| Metric | Meaning |
|---|---|
| `hit@K` | Share of answerable cases with at least one relevant chunk in the top K |
| `recall@K` | Share of each case's evidence quotes found in the top K (averaged) |
| `mrr` | Average of 1 / rank of the first relevant chunk |
| `ndcg@10` | Are all the needed chunks near the top? |
| `doc_hit@5` | An expected document is in the top 5 (any chunk of it) |
| `sent_relevant`, `sent_recall` | The same, for the chunks that would actually be **sent to the model** (top_k, then threshold, duplicates and token budget) |
| `false_not_found` | Answerable cases where nothing passes `retrieval_min_score` |
| `abstain_rate` | Unanswerable cases where nothing passes the threshold |
| `latency_ms_*` | Query embedding + search time |

A chunk is **relevant** when it comes from an expected source and contains one of the case's evidence
quotes (compared on letters and digits only, so "Rs." vs "₹" and PDF line breaks don't matter).

Then follow `kartivo/review-checklist.md` section B: read the worst 10 cases, decide keep or undo.
