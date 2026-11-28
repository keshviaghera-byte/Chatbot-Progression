# 08 · Rebuild roadmap for V2

This continues the V1 plan ([v1/14](../v1/14-rebuild-roadmap.md)), which ended at stage 12 with a containerised chat app. Same format: a goal, what to learn, what to build (described, not coded), where to look *after* trying, and a checkpoint.

> Try first, then compare. If you're stuck for more than about 30 minutes, read the referenced file, close it, and write your own version from memory.

```mermaid
flowchart TB
    S12["Stage 12 (V1)<br/>Docker + self-check"] --> S13[Stage 13<br/>Docker-first workflow]
    S13 --> S14[Stage 14<br/>Roles and runtime settings]
    S14 --> S15[Stage 15<br/>Usage and limits]
    S15 --> S16[Stage 16<br/>Safe uploads]
    S16 --> S17[Stage 17<br/>Ingestion pipeline]
    S17 --> S18[Stage 18<br/>Retrieval and cited answers]
    S18 --> S19[Stage 19<br/>Admin pages]
    S19 --> S20[Stage 20<br/>Customer UI and hardening]
    S20 --> S21[Stage 21<br/>Model switch and acceptance]
```

---

## Stage 13: Docker-first workflow
**Learn:** [07](07-docker-and-testing.md)

**Build:**
- split the backend Dockerfile into stages: `base`, a `models` stage that downloads the embedding model, `dev` and `runtime`
- a `tests` service (compose profile) that runs pytest against the database container
- a hot-reload override file, and a separate compose project for browser tests with its database in `tmpfs`
- one wrapper script with a command per task

**Reference:** [`backend/Dockerfile`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/Dockerfile), [`docker-compose.e2e.yml`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/docker-compose.e2e.yml), [`scripts/dev.sh`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/scripts/dev.sh)

**✅ Checkpoint:** with Python uninstalled from your computer, you can run the app, the tests and the browser tests.

## Stage 14: Roles and runtime settings
**Learn:** [04 §4.1–4.3](04-admin-area.md)

**Build:**
- `organizations` and `memberships` tables; a `require_admin` dependency answering 403
- reserved first-admin emails: sign-up refuses them; a CLI creates them with the password from stdin
- a settings row (JSONB plus a `version`) seeded from `.env`, with field rules, cross-field rules, optimistic saves and an audit event in the same transaction
- disabling a user: delete their sessions and cancel their replies in progress

**Reference:** [`admin/runtime.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/runtime.py), [`admin/users.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/users.py), [`cli.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/cli.py)

**✅ Checkpoint:** two simultaneous settings saves → exactly one succeeds, the other gets `settings_conflict`; a customer gets 403 on every admin route.

## Stage 15: Usage and limits
**Learn:** [04 §4.4](04-admin-area.md#44-usage-and-limits)

**Build:** a daily token limit counted from `llm_calls` in a configurable time zone; refused requests recorded as `rejected` rows; a usage report grouped by day, model or user, never returning content.

**Reference:** [`admin/usage.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/admin/usage.py)

**✅ Checkpoint:** a customer over the limit gets `daily_limit_reached` with the reset time; failed calls didn't count against them.

## Stage 16: Safe uploads
**Learn:** [02 §2.1–2.2](02-documents-and-ingestion.md), [05 §5.2](05-security-in-v2.md#52-uploads)

**Build:**
- a streaming multipart receiver with a running size limit and sha256
- a content sniffer (PDF magic bytes, text decoding), a filename cleaner, ID-based storage
- quotas checked before the body and again under row locks; duplicates by hash within a scope
- nginx: a larger body limit only on the upload paths, with request buffering off

**Reference:** [`documents/upload.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/upload.py), [`documents/validation.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/validation.py), [`documents/service.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/service.py)

**✅ Checkpoint:** a 30 MB upload is refused *before* it finishes uploading; a PNG renamed `.txt` is refused; two parallel uploads can't exceed a quota.

## Stage 17: Ingestion pipeline
**Learn:** [02 §2.3–2.7](02-documents-and-ingestion.md#23-extraction-in-a-sandbox)

**Build:**
- the extractor as a subprocess with an empty environment, the file on stdin, self-imposed limits and a timeout that kills the process group
- cleaning (hyphenation, repeated headers, whitespace) that never empties a page
- a structure-aware chunker with overlap and page ranges; measure tokens with the embedding model's tokenizer
- an embedder interface with a real and a fake implementation
- a job runner: `SKIP LOCKED` claims, a fencing token, backoff, startup recovery, a one-transaction save

**Reference:** [`documents/extract.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/extract.py), [`ingestion/`](https://github.com/keshviaghera-byte/Chatbot-Progression/tree/v2.0/backend/app/ingestion), [`embeddings/`](https://github.com/keshviaghera-byte/Chatbot-Progression/tree/v2.0/backend/app/embeddings)

**✅ Checkpoint:** kill the API during processing; on restart the document is processed again. A corrupt PDF fails with a clear code and the API never crashes.

## Stage 18: Retrieval and cited answers
**Learn:** [03](03-retrieval-and-answers.md)

**Build:**
- pgvector search with an HNSW index (`iterative_scan` on) for company chunks, and exact search scoped by owner and chat for customer files
- a relevance threshold, **calibrated** on a small question set you write yourself
- evidence selection within a budget (customer files first, whole sources only, no near-duplicates)
- the new prompt: composed system message with platform rules last, then the summary, the evidence, the history and the message; our tags escaped in all untrusted text
- the citation check, the `citations` event and stored sources; the masked gap log

**Reference:** [`retrieval/`](https://github.com/keshviaghera-byte/Chatbot-Progression/tree/v2.0/backend/app/retrieval), [`chat/rag.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/chat/rag.py), `scripts/calibrate_retrieval.py`

**✅ Checkpoint:** a question answered in a document cites it; an invented `[S9]` disappears; an unrelated question gets "couldn't find it" plus the support contact; another customer's file is never in the evidence.

## Stage 19: Admin pages
**Learn:** [06 §6.4](06-frontend-in-v2.md#64-the-admin-pages)

**Build:** the knowledge base (XHR upload with progress, status polling), document preview, search playground, settings with a live budget bar from a preview endpoint, users, the usage dashboard, gaps and the audit log; an e2e admin seeded through the CLI.

**Reference:** [`features/admin/`](https://github.com/keshviaghera-byte/Chatbot-Progression/tree/v2.0/frontend/src/features/admin)

**✅ Checkpoint:** an invalid budget is flagged before saving and Save is disabled; an uploaded document reaches "Ready" without a page reload.

## Stage 20: Customer UI and hardening
**Learn:** [06 §6.2–6.3](06-frontend-in-v2.md#62-attaching-files), [05 §5.6](05-security-in-v2.md#56-rendering-model-output-safely)

**Build:**
- the paperclip with a privacy notice, an upload store outside React, the attachment bar, the held first message
- a remark plugin for citation chips and the general-answer callout; the accessible source panel (drawer and bottom sheet)
- markdown hardening (no images, safe links) and a strict CSP; an e2e fixture that fails on any CSP violation

**Reference:** [`features/chat/`](https://github.com/keshviaghera-byte/Chatbot-Progression/tree/v2.0/frontend/src/features/chat), [`frontend/security-headers.conf`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/security-headers.conf), [`e2e/fixtures.ts`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/e2e/fixtures.ts)

**✅ Checkpoint:** keyboard only: open a source, move with ← and →, close with Esc, land back on the chip. A reply containing an image URL makes no network request.

## Stage 21: Model switch and acceptance
**Learn:** [04 §4.6](04-admin-area.md#46-switching-the-embedding-model-safely), [07 §7.6](07-docker-and-testing.md#76-the-self-check-extended)

**Build:** the three-phase embedding-model switch (add target chunks, promote in one transaction, cancel); doctor checks for V2; a test matrix mapping every roadmap scenario to its tests; an acceptance review where every claim cites a test or a check you ran.

**Reference:** [`ingestion/model_switch.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/model_switch.py), `docs/test-matrix.md`, `docs/v2-acceptance.md`

**✅ Checkpoint:** during a switch, every answer still cites documents; after it, only the new model's chunks remain.

---

## Practice exercises (beyond V2)

1. **OCR:** run Tesseract on pages without text, behind a setting, and measure the cost per page.
2. **DOCX support:** add a parser inside the same sandbox and extend the content sniffer.
3. **A second real embedding model:** bundle one more 384-dimension model, run a real switch, and compare retrieval on the seed set.
4. **Hybrid search:** combine vector scores with Postgres full-text search, and measure whether answers improve.
5. **Start V3:** an evaluation harness that scores retrieval and answers automatically (roadmap §18).

**Next:** [09 · Lessons learned in V2 →](09-lessons-learned.md)
