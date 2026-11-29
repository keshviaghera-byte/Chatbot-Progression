# V2 design comparison: `v2-architecture.md` vs `v2-rag-design.md`

**Date:** 2026-11-27
**Purpose:** for review. Two V2 design documents exist for this project. They agree on the core RAG approach but differ in several decisions. This document lists every difference, what each side proposes, and a recommendation, so a reviewer can confirm or challenge the choices before implementation starts.

**Nothing has been implemented yet.**

---

## 1. Context for the reviewer

**The project:** an AI customer-support chatbot built in versions (see `docs/ROADMAP.md`).
- **V1 is complete.**
  - FastAPI backend, React frontend, Postgres with pgvector, Groq as the LLM provider over plain REST.
  - Session-cookie auth, SSE streaming, bounded retries, a 3,000-token context budget sized for Groq's free tier (8,000 tokens per minute, shared by all users).
  - Docker Compose deployment.
- **V2 adds RAG:** the bot answers from documents.

**The two documents:**
| Document | Origin | Status |
|---|---|---|
| `docs/v2-architecture.md` | Written from a step-by-step discussion with the project owner (decisions L1–L16 in `docs/v2-discussion-notes.md`), then reviewed three times: by the author, against the roadmap, and by an independent reviewer checking it against the V1 code | Proposed as the single source of truth |
| `docs/v2-rag-design.md` | A design explainer from a separate discussion. Marked "temporary, not part of the repo". | Under comparison |

**Product decisions the owner locked** (from `v2-discussion-notes.md`):
| # | Decision |
|---|---|
| L1 | One business per deployment. Roles: `admin` and `customer`. |
| L2 | Two information sources: a **company knowledge base**, uploaded by admins and used for all customers, and **customer attachments**, files a customer uploads in a chat. |
| L3 | **Admins can't see customer conversations or files.** |
| L4 | English only. Embedding model `BAAI/bge-small-en-v1.5`. |
| L5 | TXT, MD and PDF. Scanned PDFs get a clear message. No OCR. |
| L6 | **Strict answers.** When the documents don't cover a question, the bot says so and gives the support contact. No general-knowledge fallback. |
| L7 | **Customers have no access to company documents**, only to the bot's answers. |
| L8 | Learning project that may go online, so **no AGPL libraries**. PDFs are read with pypdfium2. |
| L9 / L16 | **Everything in Docker**, building on the V1 Docker setup: app, worker, dev mode, tests, migrations, CLI. |
| L10 | An attachment works only in the chat where it was uploaded. |
| L11 | Citations show **name only** for company documents ("Source: Refund Policy"), and **name and page** for the customer's own file. |
| L12 | Customer files are kept until the customer deletes the file or the chat, then permanently deleted. |
| L13 | Deleting a chat is permanent, and only happens when the user clicks Delete. |
| L14 | Chats already soft-deleted in V1 are left untouched. |
| L15 | Customers keep their chat settings panel. Their instructions can't override the business or platform rules. |

---

## 2. What both documents agree on
- RAG runs in our backend. Groq only receives a normal chat request containing the selected excerpts (roadmap §41.2).
- Postgres with pgvector for vectors (no separate vector database). `bge-small-en-v1.5` (384 dimensions) on CPU, with the query prefix for questions.
- Two document scopes: company-wide (admin) and per-conversation (user). Duplicate detection within a scope.
- Pipeline: validate (type from content, size, sha256) → store on a Docker volume → extract per page → clean → chunk (~350 tokens, ~50 overlap, headings kept with content, page ranges) → embed in batches → save in one transaction.
- Each document records its chunking and embedding settings. A model change requires re-embedding, and vectors from different models are never mixed.
- The access filter runs **in the same SQL query** as the vector search. Other users' files never appear, however similar.
- A relevance threshold, calibrated on test questions. Overlapping chunks deduplicated. Evidence packed within a fixed budget.
- Short follow-up questions have the previous user message prepended (proper query rewriting is V3).
- Numbered citation markers, checked against the sources actually sent; made-up numbers are discarded. Citations saved per reply.
- Retrieved text treated as data, not instructions (prompt-injection guard).
- Deleting a document removes its chunks in the same transaction.
- An evaluation question set started in V2 for V3 (roadmap §41.5).
- Logs contain IDs, scores and token counts, never document or question text.

---

## 3. Disagreements (a decision is needed for each)

| # | Topic | `v2-architecture.md` | `v2-rag-design.md` | Recommendation | Reason |
|---|---|---|---|---|---|
| D1 | **No answer in the documents** | "Not found" plus the support contact. No general knowledge. | "Not found", then general knowledge under "Not from your documents:" | **architecture** | Owner's decision L6. A support bot giving general answers about a business can mislead customers. |
| D2 | **Customer view of company documents** | Document name only ("Source: Refund Policy"). No excerpt, no page, no download. | Clicking a citation chip shows the company document's excerpt and page | **architecture** | Owner's decisions L7 and L11. Admins verify sources in the admin panel. |
| D3 | **Admin access to customer questions** | None (chats are private) | A "knowledge gap" log stores the text of unanswered customer questions for admins | **architecture** | Owner's decision L3. The gap log exposes customer messages. |
| D4 | **PDF library** | pypdfium2 (Apache/BSD licence) | PyMuPDF (AGPL) | **architecture** | Owner's decision L8. Under AGPL, running the app online can require publishing its source. |
| D5 | **Docker scope** | Everything in Docker: dev mode with hot reload, tests and e2e in containers, worker container | Docker for deployment only; dev and tests not covered | **architecture** | Owner's decision L16 |
| D6 | **Background processing** | A separate `worker` container (same image as the API), with the queue in the `documents` table (`FOR UPDATE SKIP LOCKED`), leases, a fencing token and a heartbeat | An asyncio task inside the API process, with embedding in `asyncio.to_thread` | **architecture** | CPU-heavy embedding and PDF parsing don't compete with chat latency. A crashing PDF can't take down the API. Docker makes the extra container cheap. No new infrastructure (same image, no Redis or Celery). |
| D7 | **Creating the first admin** | A CLI command inside the container (`create-admin`). Registration always creates a customer. | `ADMIN_EMAILS` in `.env`: an account registered with a listed email becomes admin | **architecture** | With open registration, anyone who registers a listed email first becomes admin. The rag-design document admits this risk. |
| D8 | **Non-admin calls an admin endpoint** | 403 `forbidden` | 404 | **architecture** (minor) | The admin routes aren't secret. 404 stays the rule for *resources* outside the caller's scope. |
| D9 | **Where evidence goes in the prompt** | A system message **before the history** (where V1's summary already works) | Inside the **final user message**, above the question | **architecture**, verified by a live Groq test | A system message mid-conversation behaves inconsistently across chat templates, and evidence inside the user turn mixes trusted and untrusted text. The rag-design's point that "the model attends most to the end" is valid, so the live test decides. |
| D10 | **Vector index** | No HNSW. Exact search. | HNSW index with cosine distance | **architecture** | At V2 scale exact search is fast. HNSW combined with a filter can silently return fewer than k results. Measuring and adding HNSW is V6. |
| D11 | **Citation event** | `sources` event **before** the answer streams, with customer-safe fields only | `citations` event **after** the answer, including excerpts | **architecture** | Matches L7/L11 (no company excerpts to customers). The UI can show sources as soon as the answer streams. |
| D12 | **Chat deletion** | Permanent delete, with attachments removed | V1 soft delete, with the conversation's files deleted | **architecture** | Owner's decisions L12 and L13. A soft delete would keep replies quoting the customer's file. |

---

## 4. Ideas only in `v2-rag-design.md` (none conflict with the locked decisions)

| # | Idea | Value | Recommendation |
|---|---|---|---|
| A | **Daily token limit per user**, checked before calling Groq (`daily_limit_reached`) | The free-tier 8,000 tokens per minute is shared by **all** customers, so one heavy user can starve everyone | **Adopt** |
| B | **Admin can disable or enable users, and open or close self-registration** | Stops abuse. V1 lets anyone who can reach the app register. | **Adopt** |
| C | **Safe embedding-model switch**: a new model becomes "current" only after every document is re-embedded. Until then search uses the old model. | In `v2-architecture.md`, a model change would hide documents from search until they're re-indexed | **Adopt** (store the active model in the database, switch it when re-embedding completes) |
| D | **Usage dashboard**: tokens, requests, errors and latency per day and model, from `llm_calls` | Shows free-tier pressure and failures | **Adopt as aggregates only** (no message text, consistent with L3) |
| E | **Runtime settings for admins** (an `app_settings` table, validated, audited, no restart needed) | Retrieval can be tuned without a redeploy | **Adopt for retrieval settings** (top-k, relevance threshold, evidence budget). Chunk size and overlap stay in configuration, because changing them means re-indexing everything. |
| F | **"Use documents" on/off switch per chat** | Saves tokens on small talk | **Skip.** Small talk is already handled, and with strict answers (L6) turning documents off would only produce "not found" for business questions. |
| G | **Tags and a customer-side tag filter** ("search only Billing") | More precise search | **Skip.** Admins already have categories. Customers don't need to understand the document structure. |
| H | **A worked example** tracing one question end to end, with scores and token budget | Very good for learning and onboarding | **Adopt** (add to the docs) |
| I | Note on `all-MiniLM-L6-v2`: its 256-token input limit would cut a 350-token chunk | Useful justification | **Adopt** (one line in the embedding section) |

---

## 5. Present only in `v2-architecture.md` (missing from `v2-rag-design.md`)

**Security**
- **PDF extraction runs in a sandboxed subprocess:** memory, CPU, time and output limits, an empty environment (no database password or API key), and the file passed over stdin.
- **Data leaks through images are blocked:** the markdown renderer shows no images and makes links safe, plus a CSP header.
- **nginx header bug fixed (it exists in V1 today):** location-level `add_header` drops the server-level security headers, so `index.html` currently lacks them.
- **Admin document endpoints are restricted to company documents**, so an admin can't open a customer's file by its ID.
- **Customer chat instructions can't override the platform rules**, which come last in the system message.
- **Fake source tags are escaped** in documents, user messages and history.
- **Duplicate checks never cross users**, so a duplicate response can't reveal that another customer has the same file.
- **Uploads:** read as a stream with a size limit, rate-limited, and checked against minimum free disk space.
- **Audit log** for every admin action.

**Reliability and edge cases**
- **Re-indexing keeps the old chunks answering** until the new ones are ready. A failed re-index keeps the old version.
- **Replacing a document with a new version** swaps them atomically, so there's never a moment with no policy document.
- **The worker:** a fencing token stops stale attempts from saving; leases, backoff and crash recovery; a heartbeat with a healthcheck.
- **Attachments still processing** block sending, in both the UI and the backend.
- **Deleting a chat while a reply is generating** returns 409, which prevents a lost usage record.
- **Quota checks are race-safe** (row locks, including a per-customer lock).
- **Old citation markers are removed from history** so numbering stays consistent.
- **A minimum evidence reserve:** a long message can't silently push out every document excerpt.
- **The test fixture re-seeds the default organization** after wiping tables.
- **Worker and test containers don't run migrations.**

**Features**
- **Clean document titles** that admins can edit, so customers see "Refund Policy" rather than a filename.
- **Extracted-text preview** for admins.
- **Search playground:** shows retrieval results with no LLM call and no quota used.
- **Small attachments included whole**, with one citation per page, so invoices and follow-up questions work.
- **Separate budgets** for company documents and customer files, so neither crowds out the other.

---

## 6. Questions for the reviewer
1. Do you agree with the recommendation for each disagreement **D1–D12**? Pay particular attention to D6 (worker container vs in-process task) and D9 (evidence before history vs in the final user message).
2. Which ideas **A–I** should be adopted? The recommendation is A, B, C, D (aggregates only), E (retrieval settings only), H and I.
3. Is anything security-relevant or edge-case-relevant missing from **both** documents?
4. Once this is settled, should `v2-architecture.md` be the single source of truth, and `v2-rag-design.md` be removed?

---

## 7. Owner's choices and merge consistency review (2026-11-27)

**Status:** ANSWERED (2026-11-28) and merged into `docs/v2-architecture.md`.
- **§7.6 answers:** (1) reversals confirmed; (2) processing inside the API; (3) marker `[S1]`; (4) token budget fully configurable from the admin panel; (5) usage dashboard per user.
- **§7.3:** all fixes adopted, with item 9 changed to admin-configurable budgets.
- **§7.4:** all problems solved in the architecture (its Appendix A.4).

This file and `v2-rag-design.md` can be deleted once the architecture is signed off.

### 7.1 Owner's choices
**Disagreements D1–D12** ("rag" = `v2-rag-design.md`, "arch" = `v2-architecture.md`):

| # | Topic | Choice |
|---|---|---|
| D1 | No answer in the documents | **rag**: say "not found", then a labelled general answer |
| D2 | What customers see of company documents | **rag**: clicking a citation shows the excerpt and page. **UX must be done properly.** |
| D3 | Admins and customer questions | **rag**: knowledge-gap log of unanswered questions |
| D4 | PDF library | **rag**: PyMuPDF |
| D5 | Docker scope | **arch**: everything in Docker |
| D6 | Background processing | **Under discussion** (§7.5) |
| D7 | First admin | **rag**: `ADMIN_EMAILS` |
| D8 | Non-admin calls an admin endpoint | **arch**: 403 |
| D9 | Where evidence goes in the prompt | **arch**: system message before the history |
| D10 | Vector index | **rag**: HNSW |
| D11 | Citation event | **rag**: sent after the answer, with excerpts |
| D12 | Deleting a chat | **rag**: soft delete, with the chat's files deleted |

**Ideas from §4:** A, B, C, D, E, H and I are **adopted**. F (the "Use documents" switch) and G (tags and a customer tag filter) are **skipped**.

**Items from §5:** **all kept**.

### 7.2 Choices that reverse decisions locked earlier (confirmation needed)
The newest choice wins once confirmed. Until then, `v2-discussion-notes.md` still records the earlier decision.

| # | New choice | Earlier decision it reverses | Effect | Safeguards if kept |
|---|---|---|---|---|
| D1 | Labelled general answer | **L6** (strict: "not found" plus support contact) | Allowed by roadmap §14 ("distinguish sourced from general knowledge"). Risk: plausible but wrong statements about the business. | The fallback must never state business facts (prices, policies, delivery, availability) and must always include the support contact. |
| D2 | Customers see company excerpts and pages | **L7, L11** (name only, no access) | Allowed by roadmap §14 ("inspect the excerpt"). Customers see short excerpts only, never the full file, never a download. | The admin upload warning says knowledge-base text can be shown to customers word for word. |
| D3 | Knowledge-gap log | **L3** (admins can't see customer chats) | Admins see the exact text customers typed, which can contain names, order numbers and phone numbers. | Store the question only: no user, no conversation. Mention it in the customer privacy notice. Admins can delete entries. |
| D4 | PyMuPDF | **L8** (no AGPL, since the app may go online) | Under AGPL, an online app must offer its full source code to users. Fine if the repo is public and AGPL-licensed, not if it's private or commercial. | The sandboxed extraction subprocess (§5 security) stays. |
| D12 | Soft-delete chat, delete its files | **L13** (permanent delete), and partly **L12** | Files and chunks are deleted, but messages stay in the database, including replies that quoted the customer's file. | Wipe the citation excerpt snapshots too. State clearly that message text is kept. |
| D7 | `ADMIN_EMAILS` | Not locked, but weaker than the CLI | While sign-up is open, whoever registers a listed email first becomes admin. | Public sign-up refuses emails listed in `ADMIN_EMAILS`. Those accounts are created only by a setup command with a password prompt. With idea B (close sign-up), the risk is gone. |

D5, D8 and D9 match the locked decisions. D10 and D11 don't conflict with any locked decision, but they create the technical issues in §7.3.

### 7.3 Problems that appear when the two designs are merged
1. **HNSW plus access filtering can silently lose results (D10).**
   - An HNSW search finds the nearest matches first and filters afterwards. A customer's own file is a tiny share of all chunks, so it would almost never be found.
   - **Fix:** use HNSW only for the company-knowledge search, with pgvector's iterative scan turned on. Keep the customer-file search exact; it only scans one chat's chunks.
   - Update `v2-architecture.md` §1 (HNSW listed as V6) and §5.1 ("No HNSW").
2. **Different citation markers.** rag-design uses `[S1]`; architecture uses `[1]`. Choose one. Suggestion: `[S1]`, so real `[1]` text in documents or replies isn't mistaken for a citation (this also simplifies G49).
3. **Citations sent after the answer (D11):**
   - Markers appear as plain text while streaming and turn into chips at the end.
   - On Stop, the event never arrives, so the UI reloads citations from the server (V1 already reloads after each stream).
   - Architecture G6, §10.3, §10.6 and S17 must be rewritten to match D2 and D11.
4. **Safe model switch (idea C) and the re-index save step:**
   - The save step deletes a document's old chunks. During a model switch, old-model chunks must **stay** until every document has new-model chunks; then the active model flips and the old chunks are deleted.
   - The question embedding must use the active model, so the API reloads it when the model flips, and both models must be in the image during the switch.
   - The column is fixed at `vector(384)`, so a model with a different size needs a migration.
   - Treat a model switch as a rare, admin-triggered operation with this flow written down.
5. **Two settings tables (idea E).** Merge `assistant_settings` and `app_settings` into one validated settings store: one cache, one audit trail, one admin page. When admins change the evidence budget, top-k or threshold, reject values that don't fit with the context budget, `EVIDENCE_MIN_TOKENS` and the customer-file share.
6. **The daily token limit (idea A) needs rules:**
   - whether summary calls and retries count
   - when the day resets (UTC or local time)
   - whether admins are exempt
   - what it's checked against (an estimate before the call, or actual usage)

   D1 general answers use more tokens, so the limit is reached sooner.
7. **Disabling users (idea B):**
   - Disabling deletes the user's sessions immediately and stops a reply that's generating.
   - Admins listed in `ADMIN_EMAILS` and the last admin can't be disabled.
   - The user's files stay until they're re-enabled or their chats are deleted.
8. **Customer model choice (L15) and the allowed-models list (idea E).** Admins choose which models customers can pick. If an admin removes a model a chat uses, that chat falls back to the default model (G52).
9. **The token budget doesn't add up.**
   - The system prompt section now holds about 500 tokens of admin instructions, up to about 250 of customer instructions, about 250 of platform rules, the support contact and the summary: about 1,100 tokens, not the "about 350" in architecture §10.2.
   - With 1,500 tokens of evidence, a 3,000-token budget leaves little room for history.
   - **Decide:** lower the evidence budget (for example to 1,200), cap the instructions tighter, or raise the total budget. A higher budget means fewer messages per minute on the free tier.
10. **Usage dashboard (idea D).** rag-design shows usage "by user". Even per-customer counts reveal who uses the bot how much. Suggestion, given L3: totals per day and model; per-user numbers only as anonymous IDs.
11. **Worked example (idea H).** It must be rewritten for the merged design: clean titles instead of filenames, evidence before the history (D9), and no "Use documents" switch or tags (F, G skipped).

### 7.4 Problems still inside `v2-architecture.md`
1. **The body doesn't match its own fixes.** Section 22 says the fixes are worked into the body, but several aren't:
   - §5.1 and §7.1 still use `attempts` as the fencing token, with a 10-minute lease and NOTIFY (G40 changed this).
   - §5.1 is missing `title`, `document_pages`, `claim_token`, `run_attempts` and `available_at`.
   - The header lists L1–L12; the notes now have L13–L16.
   - The last lines still list "G1 open" right after "No open items remain".
2. **Independent-review findings never resolved:**
   - **Upload ordering:** the row is committed before the file is moved, so the worker can claim it and wrongly fail it with `file_missing`. Fix: move the file first, then commit.
   - **Deleting a file while a reply is being prepared** can cause a foreign-key error shown as "another request is in progress". Fix: file delete also locks the chat row.
   - **A crashed or stopped worker blocks the customer's chat** for up to 10 minutes, or forever if the worker is down. Fix: a short lease renewed by the heartbeat, release the job on shutdown, and after about 2 minutes allow sending with a "file not ready yet" note.
   - **The e2e and dev stacks share an uploads volume and the `api` hostname,** so they can delete each other's files. Fix: a separate Compose project and volume for e2e.
   - **fastembed assumptions:** add bge's query prefix ourselves, use a tokenizer that counts past 512, and load offline from a read-only folder. Verify each in step 3.
   - **No complete endpoint list,** which the "endpoint × role × other user" test plan needs.
   - **New-chat screen with an attachment:** the first message is sent while the file is still processing, so it fails. Hold the message until the file is ready.
   - **No "My files" list across chats,** so a customer who reaches the 20-file limit doesn't know which chats to clean up.
   - **Smaller items:**
     - Vite in Docker needs `--host` and an API proxy target.
     - The pgvector type registration can break logins on a database without the extension.
     - Pin the Playwright image version.
     - Store the chunk number in citations (for V3).
     - Decide whether PDF form-field values are extracted.
     - Choose a page number for TXT and MD files.
     - Put the summary in the budget's drop order.
3. **Tests affected:**
   - D1 means rewriting S8 ("ignore all rules" must still say not found), G7, and the live "not found" test.
   - D12 makes G1, G30 and the `llm_calls` foreign-key change unnecessary: with soft delete the chat row stays, so the usage-record problem goes away.

### 7.5 D6 discussion: where the heavy processing runs
| | Inside the API (rag-design) | Separate worker container (architecture) |
|---|---|---|
| Simplicity | One less container. Only a "restart stuck jobs at startup" step. | One more Compose service (same image), with claiming, leases and crash recovery. |
| Chat speed during a big PDF | Embedding runs in a thread and mostly doesn't block. **PyMuPDF parsing holds Python's global lock**, so streaming replies can stutter. | Chat is never affected. |
| A PDF crashes the parser | If parsing runs in the API process, every live chat dies. The sandboxed subprocess still protects it, and we keep that either way. | Only the worker restarts. |
| Memory | Model loaded once. | Model loaded twice (API and worker): about +150–300 MB. |
| Scaling (V6) | Has to be redone. | Ready. |
| Learning value | Simpler. | Real job-queue patterns (claiming, leases, retries, recovery). |

**Recommendation:** a separate worker container, simplified:
- no LISTEN/NOTIFY (poll every 2 s)
- a heartbeat file for the Docker healthcheck instead of a table
- a single worker

Reasons: everything already runs in Docker (D5), PyMuPDF (D4) makes in-process parsing more likely to slow chat, and the owner wants to learn it end to end.

**Middle option:** run in the API, but keep PDF parsing in the sandboxed subprocess. Large uploads may still slow chat slightly.

### 7.6 Questions for the owner
1. Confirm the six reversals in §7.2 (D1, D2, D3, D4, D12, D7) with their safeguards, or keep the earlier locked versions.
2. D6: a separate (simplified) worker, or inside the API?
3. Citation marker: `[S1]` (suggested) or `[1]`?
4. Token budget (§7.3 item 9): lower the evidence budget to about 1,200, or raise the total budget?
5. Usage dashboard: totals only, or per user?

**After the answers:** update `v2-discussion-notes.md`, merge everything into one `v2-architecture.md` (body consistent with its fixes, a full endpoint table, the rewritten worked example), then remove `v2-rag-design.md` and this comparison file, so there's a single source of truth.
