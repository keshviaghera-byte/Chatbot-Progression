# AI Business Assistant

A customer-support chatbot that grows over several versions: chat → document Q&A (RAG) → evaluation → tools → memory → production readiness. See `docs/ROADMAP.md`.

**Status: V6 complete, pending owner sign-off**: the app is measured, faster under load, resilient (model fallback, provider and database outages, restarts) and **deploy-ready** on this machine or any Linux VM/VPS with Docker, with documented deploy, rollback, backup and restore (`docs/v6-acceptance.md`, `docs/deployment.md`, `docs/operations.md`). It is not deployed to a server yet (owner decision). V5: the assistant remembers a few useful things about each customer who opts in (preferred language, city, sizes, open issues) and uses them only when relevant; customers see every change with Undo and manage everything on their Memory page; admins see numbers only (`docs/v5-acceptance.md`). Earlier: V4 tool use (`docs/v4-acceptance.md`), V3.5 RAG pipeline and evaluations in the admin panel (`docs/v3.5-acceptance.md`), V3 advanced retrieval and evaluation (`docs/v3-acceptance.md`), V2 documents and RAG (`docs/v2-acceptance.md`), V1 chat (`docs/v1-acceptance.md`). V6 is the last roadmap milestone.

- **Production readiness (V6):** Admin → Operations shows P50/P95/P99 latency, error/retry/fallback rates, per-route API times, each model's remaining quota and the estimated cost per successful reply. When a model is rate limited or down, another one answers (before any output, never after a tool ran). `scripts/deploy.sh` deploys a version with a backup first and rolls back by itself if it isn't healthy; `scripts/backup.sh` / `restore.sh`; secrets as files; startup checks that refuse unsafe production settings; optional HTTPS with Caddy. Load and fault tests (`docs/eval/performance.md`).
- **Memory (V5, off until an admin switches it on; each customer opts in):** learns short facts from the customer's own messages ("remember…" right away, otherwise every few messages), never payment data, IDs, addresses, contact details, health, beliefs or other people; shows "Memory updated · Undo" and "Used N memories" under replies; temporary chats; a Memory page to see, edit, delete and export; Admin → Memory for settings and numbers.

- **Tools (V4, off until an admin switches them on):** the assistant looks up products, works out price quotes with the shop's rules, shows a signed-in customer the status of **their own** orders and prepares support tickets that are only created when the customer clicks **Confirm**. Each step shows in the chat ("Look up order KRT-…"); Admin → Tools switches each tool on or off, shows its cost per request and its calls; Admin → Tickets lists the tickets. Demo data (Kartivo products and orders) loads from Admin → Tools.
- **Company knowledge base (admins):** upload PDF, TXT or Markdown; see processing status, the extracted text and chunks; enable, replace, re-index or delete. A search playground shows what the bot would use.
- **Customer files:** attach a PDF or text file to a chat and ask about it. Files are private to their owner and chat, and deleted with the chat.
- **Answers with sources:** numbered citation chips open the exact excerpt used (drawer on desktop, bottom sheet on mobile). When the documents don't answer, the bot says so, gives the support contact and, if allowed, adds a clearly labelled general answer.
- **Better retrieval (V3):** hybrid search (vectors + keywords), a reranker, optional LLM query rewriting, keyword rescue, MMR and compression, each measured on a 122-question test set (`docs/eval/`).
- **RAG pipeline page (V3.5):** every technique on one page with an on/off switch, what it does, its cost (wait, tokens, memory) and its measured effect; presets; changes apply from the next message.
- **Evaluations page (V3.5, V4, V5):** run a retrieval evaluation (free), an answer evaluation with an LLM judge, a **tool-use** or a **memory** evaluation (the paid ones show the quota cost first) on the built-in sets or your own test sets, watch progress, read every question, compare two runs, and load a run's settings into the pipeline.
- **Admin area:** runtime settings (token budget with a live check, models, retrieval, access, embedding-model switch), tools and their call log, support tickets, users and roles, usage per day/user/model, unanswered-question log, audit log.
- **Chat:** streaming replies, saved conversations, Stop and Retry, per-conversation model settings.
- **Accounts:** login, with each user seeing only their own conversations.
- **Robustness:** bounded retries, context budgeting with optional summarising, and usage/latency accounting.
- **Stack:** a React UI over a FastAPI backend, using Groq's hosted models over plain REST.

## Quick start (Docker, recommended)
You need [Docker Desktop](https://docs.docker.com/get-docker/) and, for real AI replies, a free [GroqCloud API key](https://console.groq.com/keys).

```sh
./scripts/setup.sh          # macOS / Linux / Git Bash
.\scripts\setup.ps1         # Windows PowerShell  (blocked? powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1)
```

The script:
1. Checks Docker.
2. Creates `.env` with a random database password.
3. Asks for your API key. Press Enter for simulated replies instead.
4. Builds and starts the containers.
5. Waits until they are healthy.
6. Runs a self-check of configuration, database, migrations and the AI provider.

Then open **http://localhost:8080** and create an account.

**Admin account (V2):** put your email in `ADMIN_EMAILS` in `.env`, run `.\scripts\dev.ps1 up`, then create the account with `.\scripts\dev.ps1 create-admin you@example.com`. It asks for a password. Public sign-up refuses emails listed in `ADMIN_EMAILS`, so nobody else can claim them. Sign in and open **Admin** in the sidebar: upload your company documents, then set the business name, support contact and instructions under Settings. The self-check fails until at least one admin exists.

| | |
|---|---|
| Check everything is OK | `./scripts/setup.sh --check` · `.\scripts\setup.ps1 -Check` |
| Self-check with a real AI call | `docker compose exec api python -m app.doctor --live` |
| Logs / status | `docker compose logs -f api` · `docker compose ps` |
| Update after `git pull` | run the setup script again (rebuilds, migrates, re-checks) |

The containers restart automatically whenever Docker runs. Sharing on your network, HTTPS, backups and troubleshooting are covered in **`docs/sharing.md`**.

```
browser ──► web (nginx :8080) ──/api──► api (FastAPI :8000) ──► Groq REST API (chat and tool calls)
             serves the React app        │  tools run inside the api, on its own data, never on the model's say-so
                                          ├──► db (PostgreSQL 16 + pgvector: data, chunks, vectors)
                                          └──► uploads volume (stored files; extraction in a sandboxed subprocess,
                                               embeddings with the bundled bge-small model, all in-process)
eval-worker (same image) ──► db: runs evaluations queued in Admin → Evaluations, one at a time, each in its
                              own process, in a throw-away `assistant_eval` database (never touches chat)
```

## Development (everything in Docker)
You only need Docker and git: Python, uv and Node run inside containers. On Windows run `scripts\dev <command>` (for example `scripts\dev up`) from Command Prompt or PowerShell: `scripts/dev.cmd` runs `scripts/dev.ps1` for you, which avoids `.ps1` files opening in Notepad. On macOS, Linux and Git Bash use `scripts/dev.sh`. The commands are the same.

| Command | What it does |
|---|---|
| `dev.ps1 up` | Build and start the app (http://localhost:8080) |
| `dev.ps1 dev` | **Dev mode with hot reload.** UI on http://localhost:5173; saving a backend or frontend file reloads it. Ctrl+C stops it. |
| `dev.ps1 down` | Stop the app (data is kept) |
| `dev.ps1 test [pytest args]` | Backend unit + integration tests (503), against the `assistant_test` database |
| `dev.ps1 live` | Opt-in tests against the real Groq API (uses quota) |
| `dev.ps1 e2e` | 32 browser tests (Playwright) in a **separate, throw-away stack**, never touching your data |
| `dev.ps1 check` | `ruff` lint and format check, TypeScript typecheck, `oxlint`, frontend build |
| `dev.ps1 eval` · `answers` · `tools-eval` · `memory-eval` | Retrieval / answer / tool-use / memory evaluation from the command line (same code as the admin panel; see `docs/eval/README.md`, `docs/eval/tools.md`, `docs/eval/memory.md`) |
| `dev.ps1 demo-data [--orders-for EMAIL]` | Load the V4 demo products, and give an account the 5 demo orders (also in Admin → Tools → Demo data) |
| `dev.ps1 migrate` · `dev.ps1 revision "msg"` | Apply migrations · create a new one (autogenerate) |
| `dev.ps1 shell` · `dev.ps1 logs [service]` · `dev.ps1 doctor [--live]` | Shell in the api container · follow logs · self-check |

Inside the containers the database is `db:5432`. From your computer it's `127.0.0.1:5433` (for tools like psql or DBeaver).

Developer tools use the dev image:
- `docker compose --profile test run --rm tests python scripts/chat_cli.py --fake`: terminal chat (drop `--fake` for real replies).
- `docker compose --profile test run --rm tests python scripts/probe_groq.py`: checks which models your Groq account offers and what each supports (`docs/providers.md`).

## Tests
`docs/test-matrix.md` maps every roadmap test scenario to the tests: `dev.ps1 test` (backend), `dev.ps1 e2e` (browser), `dev.ps1 live` (real provider).

V6 adds load and fault tests in their own throw-away stack: `dev.ps1 load --users 20 --turns 3 --kb-dir /kb` (fake LLM with real timing, no quota) and `scripts/fault-tests.sh` (Git Bash: bursts, rate limits, provider and database outages, interrupted streams, API restarts, large uploads), plus `scripts/backup-restore-test.sh` (deploy, automatic rollback, backup, destroy, restore, verify). Results: `docs/eval/performance.md`, `docs/v6-acceptance.md`.

The fake provider (`PROVIDER=fake`) echoes your message. Putting a marker in a message simulates provider behaviour:
- failures: `[fake:rate_limit]`, `[fake:unavailable]`, `[fake:timeout]`, `[fake:cut]`, `[fake:fail_once]`
- other behaviour: `[fake:slow]`, `[fake:length]`
- V2 answers: `[fake:cite]` (cites source 1), `[fake:cite_all]`, `[fake:bad_cite]` (an invented number, removed by the check), `[fake:general]` (a labelled general answer)
- V5 memory (when the request is a memory extraction): `[fake:memory {json}]` (propose an operation), `[fake:memory_bad_json]`, `[fake:memory_json_failed]`
- V4 tools (only when tools are offered): `[fake:tool:NAME {json}]` (call a tool), `[fake:tool_note]` ("Let me check."), `[fake:tool_loop]`, `[fake:tool_use_failed]`, `[fake:obey]` (follows instructions planted in documents and tool results, for the security tests)

See `app/providers/fake.py` for the full list. Tests also use a fake embedder (`EMBEDDER=fake`); the e2e stack runs the real bge model.

## Configuration
All settings live in `.env`, and `.env.example` documents every variable. The most important ones:

| Variable | Default | Purpose |
|---|---|---|
| `GROQ_API_KEY` | — | Groq key (never sent to the browser or logged) |
| `PROVIDER` | `groq` | `fake` = simulated replies, no network |
| `DEFAULT_MODEL` | `qwen/qwen3.8-27b` | Must exist in `backend/app/providers/models.toml` |
| `DEFAULT_SYSTEM_PROMPT` | built-in support prompt | Used for new conversations |
| `CONTEXT_BUDGET_TOKENS` | `3000` | Input-token budget per request (Groq free tier: 8000 tokens/min) |
| `CONTEXT_SUMMARIZATION` | `false` | Summarise trimmed history in the background (extra LLM call) |
| `ADMIN_EMAILS` | — | First admins (created with `create-admin`; sign-up refuses them) |
| `KB_MAX_FILE_MB` · `ATT_MAX_FILE_MB` | `25` · `10` | Upload limits for company documents and customer files |
| `ATTACHMENT_WAIT_MAX_S` | `120` | How long a message waits for a file that is still processing |
| `RETRIEVAL_MODE` · `RERANK_MODEL` · `QUERY_REWRITE_ENABLED` · … | `hybrid` · jina-tiny · `false` | Seeds for the RAG techniques; after the first start they are changed in Admin → RAG pipeline. `RERANK_MODEL` decides which reranker is loaded |
| `EMBEDDING_MODEL` · `EMBEDDING_MODELS_BUNDLED` | `BAAI/bge-small-en-v1.5` | Embedding model, and the models baked into the image (switchable in Admin → Settings) |
| `UPLOADS_MIN_FREE_MB` | `2048` | Uploads are refused below this free space |
| `TOOLS_ENABLED` | `false` | Seed for "Let the assistant use tools"; after the first start it is changed in Admin → Tools |
| `MEMORY_ENABLED` | `false` | Seed for "Remember things about customers"; after the first start it is changed in Admin → Memory |
| `WEB_PORT` | `8080` | Port of the web UI (Docker) |

| `COOKIE_SECURE` | `false` | Set `true` when serving over HTTPS |

Most behaviour (business name, instructions, support contact, models, token budget, retrieval techniques, sign-up, daily token limit) is set in **Admin → Settings** and **Admin → RAG pipeline** at runtime; `.env` only seeds the first values.

## API overview
Interactive docs: http://localhost:8000/docs (local dev). Every error uses `{"error": {"code", "message", "retryable", "request_id"}}`.

| Method | Path | Notes |
|---|---|---|
| POST | `/api/auth/register` · `/api/auth/login` · `/api/auth/logout` | Session cookie (httpOnly) |
| GET | `/api/auth/me` | |
| GET/POST | `/api/conversations` | List own / create (`title`, `system_prompt`, `settings`) |
| GET/PATCH/DELETE | `/api/conversations/{id}` | |
| GET | `/api/conversations/{id}/messages` | Ordered history |
| POST | `/api/conversations/{id}/messages` | **SSE.** Body `{client_message_id, content}` |
| POST | `/api/conversations/{id}/messages/{assistant_id}/retry` | **SSE.** Regenerates the latest failed, partial or cancelled reply |
| GET | `/api/models` · `/health/live` · `/health/ready` | Customers see only the models the admin allowed |
| GET | `/api/assistant` | Business name, welcome message, allowed models, instruction limit |
| GET/PUT | `/api/admin/settings` | **Admin.** Runtime settings incl. the token budget; `version` for conflict detection |
| GET · PATCH | `/api/admin/users` · `/api/admin/users/{id}` | **Admin.** List and search · `role`, `disabled` |
| GET | `/api/admin/audit` | **Admin.** Read-only audit log |
| GET | `/api/admin/usage?from=&to=&group_by=day\|model\|user` | **Admin.** Tokens, requests, errors, latency (P95), daily-limit hits; numbers only |
| POST | `/api/admin/settings/preview` | **Admin.** Validate a settings draft and compute its budget, without saving |
| GET/POST | `/api/admin/settings/embedding-model` (+ `/cancel`, `/retry`) | **Admin.** Status and the safe embedding-model switch |
| GET/POST · GET/PATCH/DELETE | `/api/admin/documents` · `/api/admin/documents/{id}` | **Admin.** Knowledge base: upload (multipart), list, edit, enable, delete |
| POST | `/api/admin/documents/{id}/replace` · `/reindex` · `/api/admin/documents/reindex-outdated` | **Admin.** Replace atomically, re-index |
| GET | `/api/admin/documents/{id}/pages` · `/chunks` · `/file` | **Admin.** Extracted-text preview; download (always as an attachment) |
| POST | `/api/admin/search` | **Admin.** Search playground (no AI call) |
| GET · PATCH/DELETE | `/api/admin/knowledge-gaps` · `/api/admin/knowledge-gaps/{id}` | **Admin.** Unanswered questions (masked, anonymous) |
| GET | `/api/admin/techniques` | **Admin.** Every RAG technique: explanation, cost, measured effect, current values, presets |
| POST · GET | `/api/admin/evals/estimate` · `/api/admin/evals/worker` | **Admin.** Cost and time of a run before starting it · is the eval worker running |
| GET/POST · GET/DELETE | `/api/admin/evals` · `/api/admin/evals/{id}` (+ `/cancel`, `/export`) | **Admin.** Evaluation runs: list, start, detail, cancel, JSON export |
| GET | `/api/admin/evals/compare?a=&b=` · `/api/admin/evals/cases` | **Admin.** Compare two runs on their shared questions · questions of a test set |
| GET/POST · GET/PATCH/DELETE | `/api/admin/eval-datasets` · `/api/admin/eval-datasets/{id}` (+ `/cases`, `/export`, `/import`) | **Admin.** Your own test sets (YAML import/export) |
| GET/POST | `/api/conversations/{id}/attachments` | Customer files of a chat (multipart upload) |
| DELETE · POST | `/api/conversations/{id}/attachments/{doc}` · `…/retry` | Remove a file (permanent) · process a failed file again |
| GET | `/api/attachments` | "My files": every file of the caller, with its chat |
| POST | `/api/conversations/{id}/actions/{action_id}/confirm` · `…/reject` | V4: the customer's Confirm / Cancel on an action card (runs it at most once; others' actions 404) |
| GET | `/api/admin/tools` · `/api/admin/tool-calls?tool=&status=&user=&cursor=` | **Admin.** Tools with cost and 7-day stats · the masked call log |
| POST | `/api/admin/demo-data/products` · `/api/admin/demo-data/orders` | **Admin.** Load demo products · give an account the demo orders (audited) |
| GET · PATCH | `/api/admin/tickets?status=` · `/api/admin/tickets/{id}` | **Admin.** Support tickets · close or reopen (audited) |
| GET · PUT | `/api/memory` · `/api/memory/settings` | V5: your memories (with provenance) · turn memory on or off for yourself |
| POST · PATCH · DELETE | `/api/memory` · `/api/memory/{id}` · `/api/memory` (all) | Add, edit, delete one, delete all (same checks as learned memories) |
| POST · GET | `/api/memory/{id}/undo` · `/api/memory/export` | Undo a change (earlier value comes back) · download your memories (JSON) |
| GET · POST | `/api/admin/memory/stats` · `/api/admin/memory/account?email=` · `/api/admin/memory/account/delete` | **Admin.** Numbers only · an account's memory count · delete an account's memories (audited) |

SSE events: `user_message` → `assistant_started` → [`memories_used`] → (`tool_started` → `tool_finished` [→ `confirmation_required`])* → `delta`* → `citations` → `usage` → [`memory_updated`] → `done`. On failure the stream ends with `error {code, message, retryable, retry_after, status}`. Messages in the history carry their `citations` (with a status: available, document_updated, document_removed, file_deleted) their tool steps (`tools`: label, status and, for an action, its confirmation card), the memories they were given (`memories`) and the memories learned from the message they answer (`memory_changes`).

## License
GNU Affero General Public License v3.0 (`LICENSE`). V2 reads PDFs with PyMuPDF, which is AGPL-licensed. If you offer this app to other people over a network, you must make its source code available to them (see `docs/sharing.md`).

## Documentation
- `docs/ROADMAP.md`: the product roadmap (V1–V6)
- `docs/v1-architecture.md`: V1 design
- `docs/v2-architecture.md`: V2 design (documents and RAG) · `docs/v2-preflight.md`: verified assumptions
- `docs/v2-acceptance.md`: V2 acceptance review and known limitations
- `docs/v3-acceptance.md`: V3 acceptance (advanced retrieval) · `docs/eval/`: the evaluation dataset, harness and every measured result
- `docs/v3.5-acceptance.md`: V3.5 acceptance (RAG pipeline and evaluations in the admin panel)
- `docs/v4-plan.md`: V4 implementation plan (tool use) · `docs/v4-architecture.md`: how tools work · `docs/v4-acceptance.md`: V4 acceptance
- `docs/v4-security.md`: tool security guarantees and their tests · `docs/eval/tools.md`: the tool-use evaluation and its first real run
- `docs/v5-plan.md` · `docs/v5-architecture.md` · `docs/v5-acceptance.md` · `docs/v5-security.md` · `docs/eval/memory.md`: V5 memory (plan, design, acceptance, security, evaluation)
- `docs/v6-plan.md` · `docs/v6-acceptance.md` · `docs/v6-architecture.md` · `docs/v6-security.md` · `docs/eval/performance.md`: V6 optimisation and production readiness (plan, acceptance, design, security run, load and fault tests)
- `docs/deployment.md`: deploy on this machine or any VM/VPS · `docs/operations.md`: runbook (upgrade, rollback, backup, restore, incidents) · `docs/domain-and-https.md`: getting a free domain name and switching on HTTPS later
- `docs/embeddings.md`: embedding benchmark and retrieval calibration · `docs/v2-live-checks.md`: real-Groq RAG checks
- `docs/test-matrix.md`: every V1, V2, V3.5, V4, V5 and V6 test scenario mapped to its tests
- `learning/`: guides to how it all works, one per version: `learning/v1/` (the chat foundations), `learning/v2/` (documents, RAG and the admin area), `learning/v3/` (advanced RAG and evaluation), `learning/v4/` (tool use), `learning/v5/` (memory) and `learning/v6/` (measuring, optimising and running it)
- `docs/decisions.md`: decision log with reasons
- `docs/providers.md`: verified Groq capabilities and limits
- `docs/v1-acceptance.md`: acceptance review and known limitations
- `docs/test-matrix.md`: test coverage map
- `docs/sharing.md`: sharing, operations and troubleshooting
