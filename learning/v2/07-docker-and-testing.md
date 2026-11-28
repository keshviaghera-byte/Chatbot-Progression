# 07 · Docker-first workflow and testing

V1 ran tests with Python on your computer and used Docker to ship. From V2 on, **everything runs in Docker**: the app, development with hot reload, tests, migrations, lint, the browser tests and the self-check. Your computer only needs Docker and git (owner requirement; `docs/v2-architecture.md` §3). This chapter explains the setup and how V2 is tested.

---

## 7.1 One command per task

`scripts/dev.sh` (Git Bash, macOS, Linux) and `scripts/dev.ps1` (PowerShell) wrap the Docker commands ([`dev.sh`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/scripts/dev.sh)):

| Command | Does |
|---|---|
| `up` / `down` | Build and start the app on :8080 / stop it (data kept) |
| `dev` | Hot reload: the backend reloads on save, the Vite dev server on :5173 |
| `test [args]` | Backend unit and integration tests, in the `tests` service |
| `live` | Opt-in tests against the real Groq API (uses quota) |
| `e2e` | Browser tests on a separate, throw-away stack |
| `check` | ruff (lint and format), TypeScript, oxlint, production build |
| `migrate` / `revision "msg"` | Apply / create Alembic migrations |
| `doctor [--live]` | Self-check of the running stack |
| `create-admin EMAIL` | Create an admin (asks for a password) |
| `shell`, `logs` | A shell in the api container, follow logs |

**A Windows lesson:** Git Bash rewrites anything that looks like a path, so `-w /app` became `C:/Program Files/Git/app`. `dev.sh` sets `MSYS_NO_PATHCONV=1` and passes Windows-style host paths.

---

## 7.2 The images

The backend image is **multi-stage** ([`backend/Dockerfile`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/Dockerfile)):

```mermaid
flowchart LR
    B["base<br/>python:3.12-slim + uv + appuser<br/>dependencies in /opt/venv"] --> M["models<br/>downloads bge-small (pinned fastembed)<br/>into /models"]
    B --> BM["base-with-models<br/>COPY --from=models /models"]
    M -.-> BM
    BM --> D["dev<br/>+ dev dependencies<br/>(tests, ruff)"]
    BM --> R["runtime<br/>app only, non-root"]
```

- **The model is baked in** at build time, so the app works offline and starts the same way everywhere. `EMBEDDING_MODELS_BUNDLED` decides which models go in, and only those can be switched to ([chapter 04](04-admin-area.md#46-switching-the-embedding-model-safely)).
- The `models` stage only re-runs when its inputs change, so code edits don't re-download anything.
- The **dev** image is shared by `dev` mode and the `tests` service; production uses **runtime**.

---

## 7.3 The compose setups

| Setup | File | Used by |
|---|---|---|
| The app | `docker-compose.yml`: `db`, `api` (2 GB memory limit), `web`, and the `uploads` and `pgdata` volumes | `up` |
| Hot reload | `docker-compose.dev.yml` (override): source mounted, uvicorn `--reload`, a `vite` service on :5173 | `dev` |
| Tests | the `tests` service, profile `test`, in the same file | `test`, `live`, `check` |
| Browser tests | `docker-compose.e2e.yml`, a **separate compose project** | `e2e` |

**Why a separate project for e2e?** Its own name (`ai-assistant-e2e`) means its own network, containers and volumes, so it can't touch your dev data, and the database lives in `tmpfs`, thrown away after every run. It runs the **real ingestion pipeline** (sandboxed PyMuPDF and the real bge model) with the fake LLM, so browser tests use no Groq quota.

```mermaid
sequenceDiagram
    participant S as dev.sh e2e
    participant C as compose (e2e project)
    S->>C: up --build --detach --wait web   (db → api → web, healthy)
    S->>C: run --rm seed   (create-admin, password on stdin)
    S->>C: run --rm runner (Playwright; its exit code is the result)
    S->>C: down -v   (always)
```

**A lesson here (decision #51):** the first version put the one-shot `seed` service inside `up --abort-on-container-exit`. When the seed finished, compose stopped *everything*, and the runner never ran. Running the steps explicitly fixed it ([`docker-compose.e2e.yml:77`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/docker-compose.e2e.yml#L77), [`dev.sh:37`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/scripts/dev.sh#L37)).

---

## 7.4 Backend tests

Same layers as V1 ([v1/12](../v1/12-testing.md)), with these V2 additions:

| Need | Solution |
|---|---|
| Fast, deterministic embeddings | `EMBEDDER=fake`: a hashed bag of words with 384 dimensions; texts sharing words score high. It has its own threshold (0.15), because its scores aren't comparable with bge's |
| Control over background jobs | Tests run with `INGEST_ENABLED=false` and drive the runner by hand: `await app.state.runner.process_next()`. No sleeps, no races |
| Real PDFs without binary files in git | [`tests/fixture_files.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/tests/fixture_files.py#L54) *generates* them with PyMuPDF at session start: clean, multi-page, table, form, scanned, mixed, encrypted, corrupt, too many pages, an invoice |
| Fake LLM behaviour for RAG | Markers in the message: `[fake:cite]`, `[fake:cite_all]`, `[fake:bad_cite]` (an invented number), `[fake:general]` |
| Isolated files | Each test gets its own `storage_dir` in a temporary folder |
| Two embedding models | The test settings bundle `fake-hash-384` and `fake-b`, so the model switch is tested end to end |

Test settings live in [`conftest.py:59` `test_settings`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/tests/integration/conftest.py#L59). The real bge model is tested separately (`test_fastembed_bge_offline_prefix_and_tokens`), and its behaviour on real text was measured and calibrated in `docs/embeddings.md`.

**A pytest lesson:** a helper imported as `test_settings` was collected as a *test*. It's imported under another name (`settings_for_test`).

---

## 7.5 Browser tests

Three spec files: `chat.spec.ts` (V1 flows), `admin.spec.ts` and `customer.spec.ts`. Every test also gets an automatic **CSP guard** ([`fixtures.ts:8`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/e2e/fixtures.ts#L8)): it watches the browser console of every page (including pages in contexts a test opens itself) and fails the test if the browser refused anything because of the Content-Security-Policy.

What they prove, among other things:
- An admin uploads a document, it really gets extracted and embedded, the preview shows the text, and the playground finds it.
- Attaching on the new-chat screen creates the chat, holds the first message until the file is ready, and the answer cites "Your file".
- The source panel opens, traps focus, closes with Esc, returns focus, moves with the arrow keys, and is a bottom sheet on a phone-sized screen.
- Replies never render images or `javascript:` links.
- Disabling a customer cuts their session immediately, and customers get 403 from the admin API.

Screenshots of key screens are written to `frontend/e2e/screenshots/` on every run, which is useful for eyeballing layout.

---

## 7.6 The self-check, extended

`scripts/dev.sh doctor` now also checks ([`doctor.py:309` `check_v2_database`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/doctor.py#L309), [`doctor.py:249` `check_process`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/doctor.py#L249)): one API process, storage writable with free space, pgvector ≥ 0.8, the HNSW index, **at least one active admin**, `ADMIN_EMAILS` without an account, stuck, queued, outdated or missing-file documents, a model switch in progress, the embedder loading offline at 384 dimensions, and whether `SOURCE_URL` is set. The admin check found a real gap on the first run: the dev database had no admin yet.

## 7.7 Exercises

1. Run `scripts/dev.sh e2e` and, while it runs, `docker ps`. Which containers belong to the e2e project, and which volumes does it create?
2. Find where a test drives ingestion with `process_next()`. Why is that better than enabling the runner and waiting?
3. Add a deliberate CSP violation (an inline `<style>` in `index.html`) and run the e2e suite. Which tests fail, and what does the failure message contain?
4. Run `scripts/dev.sh doctor` and read every V2 line. Which check would catch a database restored without its files?

**Next:** [08 · Rebuild roadmap for V2 →](08-rebuild-roadmap.md)
