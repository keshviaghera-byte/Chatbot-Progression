# AI Business Assistant

One evolving AI business-assistant app (customer-support chatbot first). Full roadmap: `docs/ROADMAP.md`.
Current milestone: **V6 (optimisation and production readiness) complete and merged into `main` (2026-12-02), pending owner sign-off**: measured and optimised (load tests, reranker/connection fixes), model routing with fallback, Admin → Operations (P50/P95/P99, errors, cost, quota), fault tests, security run over every route, and a deploy-ready production stack (secrets, startup checks, deploy with automatic rollback, backup/restore tested); not deployed to a server (owner decision) (`docs/v6-acceptance.md`, `docs/v6-architecture.md`, `docs/v6-security.md`, `docs/eval/performance.md`, `docs/deployment.md`, `docs/operations.md`). V5 (memory): `docs/v5-acceptance.md`. V4 (tool use): `docs/v4-acceptance.md`. V3.5: `docs/v3.5-acceptance.md`; V3: `docs/v3-acceptance.md`; V2: `docs/v2-acceptance.md`; V1: `docs/v1-acceptance.md`. Decisions in `docs/decisions.md` (V6: #91–#96). V6 is the last roadmap milestone; open items are the owner decisions in `docs/v6-acceptance.md`.

## Stack
- Backend: Python 3.12 (uv) · FastAPI · Pydantic v2 · SQLAlchemy 2.0 async + asyncpg · Alembic · HTTPX · structlog
- DB: local Docker `pgvector/pgvector:pg16` (`docker compose up -d`, port 5433): `assistant` for dev and `assistant_test` for tests
- Frontend: React + Vite + TypeScript + Tailwind + shadcn/ui + assistant-ui (ExternalStoreRuntime)
- Tests: pytest + respx (provider mocks) · Playwright (e2e with `PROVIDER=fake`)

## Commands (everything runs in Docker; the host only needs Docker and git)
- First-time setup: `./scripts/setup.sh` (or `.\scripts\setup.ps1`); UI on :8080.
- Everyday: `scripts\dev <cmd>` (Windows cmd or PowerShell; `dev.cmd` runs `dev.ps1`) or `scripts/dev.sh <cmd>`:
  - `up`, `dev` (hot reload, UI :5173), `down`
  - `test [pytest args]`, `live` (real Groq, uses quota), `e2e` (separate throw-away stack), `check` (ruff, typecheck, lint, build)
  - `eval`, `answers`, `tools-eval`, `memory-eval` (evaluations; the last three use quota), `demo-data [--orders-for EMAIL]` (V4 demo products and orders)
  - On this machine memory is tight: never run the backend suite and e2e at the same time; stop the app stack (`down`) before e2e
  - `migrate`, `revision "msg"`, `shell`, `logs [svc]`, `doctor [--live]`
  - `load [args]` / `load-down` (V6 load tests, separate stack, fake LLM with real timing)
- Production (bash; Git Bash on Windows): `scripts/prod-init.sh`, `scripts/deploy.sh [--rollback|--status]`, `scripts/backup.sh`, `scripts/restore.sh <dir> --yes`; tests: `scripts/fault-tests.sh`, `scripts/backup-restore-test.sh` (stop other stacks first).
- Database shell: `docker exec -it ai-assistant-db-1 psql -U assistant -d assistant`.
- Inside containers the DB host is `db:5432`. `127.0.0.1:5433` is only for connecting from the host.
- Running Python on the host is no longer required. The host `python` is 3.14 without uv, so don't rely on it.

## Rules (from roadmap §3 and §43)
- Call LLM providers with direct REST via HTTPX. No provider SDKs, and keep provider details inside `app/providers/`.
- Never assume model IDs, quotas, or capabilities. They must come from the probe (`backend/scripts/probe_groq.py`) and be recorded in `docs/providers.md`.
- Groq free tier allows 8000 TPM. A 413 means the request is too large and is never retried. Ignore `reasoning` deltas (see `docs/providers.md`).
- Retries are bounded, honour `Retry-After`, and never retry after the first streamed token or after side effects.
- The backend authorizes every conversation operation. Other users' resources return 404, and user IDs are never taken from request bodies.
- No secrets in code, logs, or commits. Update `.env.example` whenever config changes.
- Don't add new infrastructure (Redis, LangChain, a vector DB, etc.) without a demonstrated need. Record such decisions in `docs/decisions.md`.
- Work in small, reviewable increments. Keep the app runnable, run the tests, and report real results only. Unverified work is stated as unverified.
- Report substantial work as: Goal / Current state / Plan / Decisions / Implementation / Verification / Limitations / Next step.
