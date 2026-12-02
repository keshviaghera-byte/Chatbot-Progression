# V6 architecture: how optimisation and production readiness are built

The design as built. Plan: `docs/v6-plan.md`; decisions #91–#96; measurements: `docs/eval/performance.md`.
V6 adds no new infrastructure to the running app. Caddy is optional and off until there is a domain.

## 1. Routing and resilience (`app/providers/routing.py`)

```
ChatService / rewrite / summary / memory extraction / judge
        │  ChatRequest(model, task, allow_fallback, ...)
        ▼
RoutedProvider ── candidates: requested model + models.toml [routes][task], filtered by capabilities
        │          skip models the QuotaTracker knows are out (429 / requests exhausted / 3 failures)
        │          none left -> ProviderNoCapacity ("service_busy"), no request sent
        ▼
GroqProvider (retries per model; a 429 is not retried when another model is next) / FakeProvider
```

- `Finish` and `ChatResult` carry the model that answered and `route` = primary/fallback. `llm_calls`
  stores `model`, `requested_model`, `task`, `route` and `prompt_version`.
- **Fallback rules:**
  - only `ProviderRateLimited`, `ProviderUnavailable` or `ProviderTimeout`;
  - only before any text or tool call reached the caller;
  - never with `allow_fallback=False`. The chat service sets that once a tool has run in the turn, and
    later steps stay on the model that answered;
  - never for `judge` or `memory_extract` (no route), or in evaluation runners
    (`MODEL_FALLBACK_ENABLED=false`).
- `QuotaTracker` is in-process (one API process, decision #8):
  - per model: the last `x-ratelimit-*` headers, a block-until time, counters;
  - a 30 s pause after 3 consecutive outages.
- Prompt versions (`app/core/versions.py`) are a SHA-256 of the fixed instructions: templates, rules and
  the admin's business instructions. Never the customer's text.

## 2. Measurement (`app/admin/operations.py`, `app/core/metrics.py`)

- **LLM calls:** `llm_calls` (V1–V6) gives P50/P95/P99 via `percentile_cont`, grouped by
  `coalesce(task, kind)`.
- **Tools:** `tool_calls.latency_ms`.
- **HTTP:**
  - the request middleware calls `MetricsRecorder.record()` for `/api/*` (and failing health checks);
  - rows wait in a bounded deque and a background task inserts them every 5 s;
  - rows older than `METRICS_RETENTION_DAYS` are deleted hourly;
  - stored: method, **route template** (`scope["route"].path`, ids replaced by `{id}` otherwise),
    status, duration.
- **Live:** quota snapshot, replies in progress (`GenerationRegistry.total_active`), DB pool, RSS memory,
  uptime.
- **Cost:** `ModelInfo.cost_usd` from `models.toml` prices (dated). The per-turn figure excludes
  evaluations.
- **Page:** Admin → Operations (`frontend/src/features/admin/OperationsPage.tsx`) refreshes every 30 s.

## 3. Retrieval under load (step 3)

```
before: plan+embed → [lock conversation → search KB → RERANK (CPU, connection held) → attachments] → reply
after:  plan+embed → search KB → COMMIT (connection back) → RERANK (≤ RERANK_CONCURRENCY at once)
                   → [lock conversation → attachments] → reply
```

- `rag.prefetch_knowledge` searches the knowledge base, ends the read-only transaction, then reranks.
  `gather` receives the result and reads only the chat's attachments under the lock.
- `CrossEncoderReranker.limiter()` is an `anyio.CapacityLimiter(RERANK_CONCURRENCY)`, passed to
  `to_thread.run_sync`. `RERANK_THREADS=0` means min(4, CPUs).

## 4. Failure handling found by the fault tests

- `socket.gaierror` (the DB host name doesn't resolve) is handled like other DB outages: a 503
  `db_unavailable`.
- `ChatService._finalise` → on failure, `_retry_finalise` keeps retrying the same write in the background
  (2, 4, 8, 16, 30 s). After that, the stale-stream release (5 min) or the startup release takes over.
- Unchanged and confirmed by the tests:
  - client disconnects finalise as `cancelled` (shielded);
  - API restarts release streaming rows;
  - the ingestion runner supervises and restarts itself;
  - per-user limits answer 429.

## 5. Production configuration (`docker-compose.prod.yml`, `app/core/prodcheck.py`)

- **Secrets:** Docker secrets in `/run/secrets`. Settings use `secrets_dir` (env vars win).
  `database_password` is injected into `DATABASE_URL` (and the eval DB URL) with SQLAlchemy's URL API, so
  any character is safe.
- **Startup checks:** `PRODUCTION_CHECKS=true` makes `create_app` raise `SystemExit` with a list of
  problems (no secret values). Without it, development and tests are unaffected.
- **Images:** `ai-assistant-api:<git commit>`. The previous tag stays on disk for rollback.
- **HTTPS:** `COMPOSE_PROFILES=https` adds Caddy (`infra/caddy/Caddyfile`) in front of nginx. The API sees
  plain HTTP from nginx, so the browser's https origin is allowed explicitly via
  `ALLOWED_ORIGINS=PUBLIC_URL`, and the startup check enforces it.

## 6. Operations scripts (`scripts/`)

| Script | Does |
|---|---|
| `lib-prod.sh` | shared: project name, compose command, env file, readiness wait |
| `prod-init.sh` | `deploy/production.env` from the example; random DB password; Groq key file |
| `deploy.sh` | build → backup (if a DB exists) → up → wait for `/health/ready` → record version; on failure start the previous version and print the restore command; `--rollback`, `--status` |
| `backup.sh` | `pg_dump -Fc` + uploads volume tar + manifest + SHA256SUMS |
| `restore.sh` | verify checksums → (with `--yes`) stop the app, recreate the DB, `pg_restore`, restore files, start, wait |
| `backup-restore-test.sh` | proves deploy, automatic rollback, backup, destroy, restore and data equality |
| `fault-tests.sh` | the eight fault scenarios against the load stack |

They are bash: Linux servers, and Git Bash on Windows (`MSYS_NO_PATHCONV`, `pwd -W` for volume paths).

## 7. Test map

- **Backend:**
  - routing: `tests/unit/test_routing.py`, `tests/integration/test_routing.py`;
  - metrics and cost: `test_metrics.py`, `test_operations.py`;
  - resilience: `test_resilience.py`, `test_rag_techniques.py::test_no_database_connection_is_held_while_reranking`;
  - security: `test_v6_security.py`, `test_scan_logs.py`;
  - production config: `test_prodcheck.py`.
- **Browser:** `admin.spec.ts` (the Operations page).
- **System:** `scripts/fault-tests.sh`, `scripts/backup-restore-test.sh`, `dev load`, and the production
  rehearsal (`docs/v6-acceptance.md`).
