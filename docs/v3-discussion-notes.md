# V3 discussion notes: locked decisions

V3 is "Advanced retrieval and evaluation" (roadmap §18–24). These are the decisions the owners locked on
2026-11-29 before any V3 code. The concepts behind them are explained in
`learning/v3/v3-advanced-rag-guide.md`.

## Goal

Move from "RAG works" to "we can measure RAG quality and improve it with proof". Every retrieval
improvement is switchable and is kept only if the measurements show it is worth its cost.

## The test knowledge base: Kartivo (fictional)

| Decision | Choice |
|---|---|
| Company | **Kartivo**, a fictional Indian online marketplace that mirrors how Amazon works. Own names and own policy wording, never a real brand or copied text (a web search found no real business with this name). Web domain `kartivo.example` |
| Categories | Electronics, Fashion, Home & Kitchen |
| Sellers | Kartivo Fulfilled items **and** third-party Seller Fulfilled items, with different rules |
| Membership | **Kartivo Plus**, a Prime-like paid membership (monthly, annual, student) |
| Size | 20 documents (13 PDF + 7 TXT), about 190 chunks |
| Source of truth | `docs/eval/kartivo/fact-sheet.md`. Every document and every answer key must agree with it |
| Where | `docs/eval/kartivo/kb/` as reviewable text; the 13 PDFs are generated at load time (like the Acme fixtures), so no binaries in git |
| Acme Lamps | Stays as the fixture for the existing automated tests; Kartivo is separate |
| Out of scope | Live order tracking ("Where is order #48213?") needs tools (V4). In V3 it is an **abstention** test |

## Evaluation and budget plan

| # | Decision | Choice | Why |
|---|---|---|---|
| D1 | Test data | The fictional Kartivo set, drafted with AI help and **reviewed by both owners** | Certain answer key, planned traps, safe to share |
| D2 | Retrieval metrics | Our own script: Recall@K, MRR, nDCG | Simple, no LLM, free, repeatable |
| D3 | Answer metrics | LLM judge on a **~25-question subset**; tool choice made at that step | Groq free tier (8000 TPM) |
| D4 | Results | JSON files with settings + git commit | Easy to diff and compare |
| D5 | Keyword search | PostgreSQL full-text search + RRF | Same database, no new infrastructure |
| D6 | Reranker | A small local model, benchmarked first, adopted only if worth it | No API cost |
| D7 | Query rewriting | Only when there is chat history, switchable | Each rewrite costs Groq tokens |
| D8 | Compression | Rules and deduplication only, no LLM | No token cost |
| D9 | Tracing | structlog spans first; Langfuse only if logs are not enough | No new infrastructure |
| — | Dataset size | ~80 questions; retrieval metrics on all of them | Free |
| — | Models | `qwen/qwen3.8-27b` for answers and the judge | No reasoning tokens, concise |
| — | Groq keys | One per owner | Two separate limits |
| — | Daily limits | Re-run `backend/scripts/probe_groq.py` before large LLM runs and record them in `docs/providers.md` | Never assume limits |

## What a human must do (cannot be automated)

- Review every knowledge-base document against the fact sheet.
- Review every answer key in the dataset (the code trusts it completely).
- Check a sample of LLM-judge scores by hand.
- Read the worst cases after each run, decide keep or undo, and sign off the acceptance criteria.

## Step plan

| Step | What |
|---|---|
| 0a | These notes + the fact sheet |
| 0b | The 20 knowledge-base documents + a builder that renders the PDFs |
| 0c | The evaluation dataset: questions, follow-up conversations, unanswerable and adversarial cases, judge subset and rubric, human review checklist |
| 1 | Evaluation harness (`dev.sh eval`): load Kartivo into a separate evaluation database, run retrieval, compute metrics, save results with settings |
| 2 | Baseline: V2 retrieval measured on Kartivo |
| 3 | Tracing |
| 4 | Hybrid search |
| 5 | Reranking (benchmark first) |
| 6 | Query rewriting for follow-ups |
| 7 | Context selection |
| 8 | Answer metrics (LLM judge on the subset) |
| 9 | Acceptance (roadmap §24) |
