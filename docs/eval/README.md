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
| `baseline-v2.md` … `selection.md`, `answers.md` | What each V3 step measured and decided; overall result in `docs/v3-acceptance.md` |
| `tools/dataset.yaml`, `tools/kb/`, `tools.md` | V4: the 40-case tool-use test set, its injected document, and what the first real run found |

## In the admin panel (V3.5)

Everything below can also be done in the browser, without the command line:

| Page | What |
|---|---|
| **Admin → RAG pipeline** | Switch each technique on or off (hybrid search, reranker, query rewriting, keyword rescue, MMR, compression, threshold, evidence budget). Each card shows what it does, its cost (wait, tokens, memory) and its measured effect. Presets: V2 baseline, V3 default, best measured. **Test the draft first** sends unsaved settings to Evaluations |
| **Admin → Evaluations** | Start a run: retrieval (free), answers with the LLM judge, or **tool use** (V4, `tools.md`) (shows estimated tokens, requests, share of the daily request limit and time first, and asks for confirmation). Pick the settings (saved, the draft, a preset or an earlier run's) and the questions (all, by type, or picked). Watch progress, cancel, open a run (metric tiles with their meaning, by-type bars, every question with a diagnosis), export JSON, run again, compare two runs (settings diff, metric changes with regressions, questions gained or lost), and **Use these settings…** to load a run's settings into the RAG pipeline draft |
| **Admin → Evaluations → Test sets** | Write questions about your own documents: where the answer is, evidence quotes (with a search to find them), expected facts, type tags, earlier messages for follow-ups. Each question is checked against the live documents; import/export uses this folder's YAML format |

Runs are executed by the `eval-worker` service (`docker compose up -d eval-worker`; decision #70), one at a time,
in the throw-away `assistant_eval` database. Admin-made test sets use a copy of the live knowledge base, which
is never changed (decision #71). The results files in `results/` are imported once as history. Answer runs and
query rewriting use real LLM quota and appear on the Usage page as kind `eval`; they don't count toward the
daily chat limit.

## Run

```bash
./scripts/dev.sh eval --label baseline                 # Windows: .\scripts\dev.ps1 eval --label baseline
./scripts/dev.sh eval --label hybrid --compare latest  # compare with the last saved run
./scripts/dev.sh eval --only cod-fee,cod-limit --no-save
./scripts/dev.sh eval --keyword-rescue 3 --compare latest  # V3.5: any technique flag; see --help
```

It takes about a minute and **calls no LLM** (no Groq quota). It wipes and rebuilds only the
`assistant_eval` database; dev and test data are never touched. The dataset is validated first, and the
run stops if an answer key is broken.

**Answer quality** (LLM judge, uses Groq quota, ~3.4k tokens per case). On a machine with little free
memory, run the 25-case subset in batches of 5 and merge them (`answers.md`):

```bash
./scripts/dev.sh answers --only id1,id2,id3,id4,id5 --label b1   # repeat for each batch
./scripts/dev.sh answers --merge FILE1,FILE2,... --label full    # no LLM calls
```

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

## Trace a bad answer

**In the app.** Every chat turn logs one `chat.turn_finished` line with a `trace` (V3 step 3,
`app/retrieval/trace.py`):

| Part | What it shows |
|---|---|
| `query` | Length of what was searched, and whether V2's follow-up rule joined the previous message (never the text) |
| `embed_ms`, `search.retrieval_ms` | Time spent |
| `search.kb_top` | The top 8 company-knowledge chunks: rank, score, document title, chunk id |
| `selection` | The threshold, the best score, how many chunks fell below it, were dropped as duplicates or didn't fit the budget, and exactly what was **sent** (label, title, rank, tokens) |
| `llm` | Model, status, time to first token, latency |
| `answer` | Which source labels the reply cited, out of those provided |

Find the turn by its `request_id` (also in the error envelope and the `llm_calls` row):

```bash
./scripts/dev.sh logs api | grep chat.turn_finished | grep <request_id>
```

Then read it top to bottom. Right chunk not in `kb_top`: a search problem (hybrid, rewriting). In
`kb_top` but not `sent`: a ranking or selection problem (reranking, budget, threshold). Sent but not
cited, or the answer is wrong anyway: a generation problem (prompt, model).

**In an evaluation run.** Each case in the results JSON has the same steps: `query`, `top5` (with
`relevant` marks), `first_relevant_rank`, `sent`, `best_score`, and timings.
