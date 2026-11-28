# V2 acceptance review

Each criterion from roadmap §16 (and the RAG behaviour rules in §14) was checked on 2026-11-28 against the code merged at the end of step 8. Every claim below is backed by a test that passed or a check that was actually run.

**Verification runs (all in Docker):**
- `scripts/dev.sh test`: 249 backend tests passed (3 more are live-only). Integration tests use real Postgres with pgvector and the fake LLM and embedder.
- `scripts/dev.sh e2e`: 20 browser tests passed on a throw-away stack with **real ingestion** (sandboxed PyMuPDF and the bundled bge model) and the fake LLM. Every test also fails on any Content-Security-Policy violation; none occurred.
- `scripts/dev.sh check`: ruff, the TypeScript build, oxlint (0 warnings) and the production build.
- `scripts/dev.sh doctor` on the dev stack: pgvector 0.8.7, HNSW index present, storage writable, bge loads offline with 384 dimensions, one API process. It also correctly reported that the dev database had no admin yet.
- Real Groq RAG checks: `docs/v2-live-checks.md`.

| # | Criterion (§16) | Status | Evidence |
|---|---|---|---|
| 1 | A user can upload a supported document | ✅ Pass | **Admins:** company documents (PDF, TXT, MD), with the upload streamed under limits and the type checked from the content (`test_admin_uploads_a_company_document`, `test_validation_by_content`; e2e `admin uploads a document…`). **Customers:** chat attachments (`test_customer_attaches_a_file_to_their_chat`; e2e `attach on the new-chat screen…`). |
| 2 | The system reports processing status | ✅ Pass | `queued → processing (stage) → indexed / failed` with a reason code, and warnings for pages without text. Shown in the admin table, the document page, the attachment chips (polled) and My files. Covered by `test_failures_get_clear_codes`, e2e `Ready` assertions and the "taking longer than usual" state after `ATTACHMENT_WAIT_MAX_S`. |
| 3 | Text and metadata are extracted and indexed | ✅ Pass | Sandboxed extraction, cleaning, structure-aware chunking with page ranges and headings, and bge embeddings in pgvector, saved in one transaction (`test_a_pdf_is_extracted_chunked_embedded_and_indexed`, `test_text_markdown_and_tables`, `test_filled_form_fields_are_extracted`). Admins can see exactly what was extracted (document preview, e2e). |
| 4 | A user can ask questions about the document | ✅ Pass | Company knowledge for everyone; customer files only in their own chat (`test_answer_cites_a_company_document`, `test_customer_file_is_included_whole_with_page_citations`). Real Groq: `docs/v2-live-checks.md`. |
| 5 | Answers include verifiable source citations | ✅ Pass | `[S#]` markers are checked against the sources actually sent, and invented ones are removed (`test_invented_citation_numbers_are_removed`). A `citations` event carries the exact excerpts, which are also stored with the message. Chips open a source panel showing the excerpt, page and kind (e2e: desktop drawer, mobile bottom sheet, keyboard). Statuses appear when the source later changes or is deleted (e2e `…marks the source as deleted`). |
| 6 | Unsupported questions are handled honestly | ✅ Pass | Below the measured threshold (0.55, `docs/embeddings.md`), the evidence says "nothing found". The rules require "couldn't find it" plus the support contact, and an optional general answer that is **labelled** (callout in the UI). A strict mode is available (`test_strict_mode_changes_the_rules`, `test_similar_but_irrelevant_content_is_filtered`, e2e `general answers are a labelled callout…`). |
| 7 | Documents and chunks are isolated by owner/tenant | ✅ Pass | Every chunk carries its kind, organisation, owner and chat. Searches filter in SQL, and other users get 404 (`test_files_are_only_used_in_their_own_chat_and_by_their_owner`, `test_files_are_private_to_their_owner_and_chat`, `test_duplicates_never_cross_owners_or_chats`). The admin API returns 403 to customers on every route (`test_admin.py`; e2e). |
| 8 | Deleting a document removes it from future retrieval | ✅ Pass | Delete and disable both stop retrieval immediately (`test_disabled_and_deleted_documents_are_never_used`). Deleting a file or a chat permanently removes its chunks, pages, file and cited excerpts (`test_deleting_a_file_wipes_it_everywhere`, `test_deleting_a_chat_permanently_deletes_its_files`; e2e My files). |
| 9 | Processing failures can be diagnosed | ✅ Pass | Specific error codes with plain-language reasons in the UI, plus structured logs (`ingest.claimed`, `ingest.stage_done` with durations, `ingest.failed` with `error_code`). `/health/ready` reports the embedder and runner state. The doctor reports stuck, queued, outdated and missing-file counts (`test_doctor.py`). Admins can see the extracted text and chunks, and use the search playground to check what retrieval returns. |
| 10 | Tests cover ingestion, retrieval, citations, access control and deletion | ✅ Pass | All 14 §17 scenarios are mapped in `docs/test-matrix.md` (V2 section), with security, robustness, upload hardening, sandboxing, job fencing, prompt injection, masking and the model switch. |

**Result: all 10 V2 acceptance criteria pass.**

## RAG behaviour rules (§14)

| Rule | How it is met |
|---|---|
| Distinguish sourced information from general knowledge | Citations for sourced statements; general answers must start with `Not from our documents:` and render as a labelled callout |
| Say so when documents don't answer | "Nothing found" evidence note plus platform rules; gaps are logged (masked) for the admin |
| Citations refer to retrieved chunks and real locations | Only labels of sources actually sent survive the check; each label maps to a stored chunk with document, pages and heading |
| The user can inspect the source excerpt | Source panel with the exact excerpt used; customers never get the full company file (owner decision D2) |
| Deleting a document removes or invalidates its chunks | Hard delete of chunks (and of customer files); stored citations keep a status (`document_removed`, `file_deleted`) |
| Failed or incomplete indexing is never shown as successful | `indexed` is set only in the same transaction as the chunks; failed re-indexes keep the previous version and say so |

## Owner requirements for V2

| Requirement | Where |
|---|---|
| Docker-first | Everything runs in Docker (`scripts/dev.*`). Tests, e2e (separate compose project), checks and the doctor all run in containers. The embedding model is baked into the image. |
| Admin side to upload company documents | Admin → Knowledge base (upload, status, preview, edit, enable, replace, re-index, delete), plus the search playground |
| Customer files answered by the bot | Paperclip in the chat, attachment bar, hold-until-ready, citations to "Your file", My files |
| Edge cases and security | See the V2 tables in `docs/test-matrix.md` and decisions #33–#53 in `docs/decisions.md` |
| Token budget configurable from the admin panel | Admin → Settings → Token budget, with a live budget bar and cross-field checks (preview endpoint), saved with version conflict detection |
| Usage per user | Admin → Usage (per day, per user, per model) |

## Known limitations (accepted for V2)
- **No OCR:** scanned pages produce no text. A fully scanned PDF fails with a clear message; a partly scanned one is indexed with a warning listing the pages.
- **Single API process:** ingestion, rate limiters, the settings cache and the model switch all live in one process. The doctor fails if `WEB_CONCURRENCY` isn't 1. Scaling out needs a separate worker and shared state (V6).
- **Embedding-model switch:** only models baked into the image (`EMBEDDING_MODELS_BUNDLED`) and with 384 dimensions can be selected. The image bundles only bge-small by default, so the admin tab says no other model is available. The switch is tested end to end with two fake models, not with a second real model. If an index job finishes just after a cancel, it can leave target-model chunks behind; they are never searched and are deleted by the next completed switch.
- **Free-tier throughput:** evidence makes each request larger. With default settings the budget bar estimates about 5–6 messages per minute for the whole Groq account.
- **English only** (owner decision): bge-small-en and the prompts are English.
- **File types:** PDF, TXT and Markdown only (no DOCX or images).
- **Held messages live in the browser:** a message waiting for a file is lost if the tab is closed before it is sent. The server's `attachments_processing` 409 remains the backstop.
- **Gap-log heuristics:** a question is logged only when it has at least 4 words, no evidence passed and nothing was cited, so some unanswered questions aren't logged.
- **CSP** is set by nginx, so the Vite dev server (`dev`, :5173) runs without it. The e2e suite runs against nginx.
- **Frontend bundle** is about 960 kB (one chunk); code-splitting the admin area is a possible later improvement.
