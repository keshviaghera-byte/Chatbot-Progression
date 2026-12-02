# V6 implementation plan: optimisation and production readiness

Status: **built** (2026-12-02, all steps; review in `docs/v6-acceptance.md`, design as built in
`docs/v6-architecture.md`). Owner decisions taken 2026-12-02 (see the end). Roadmap §35–§40. V5 is
complete on `main` (`docs/v5-acceptance.md`). Sections marked **[owner Qn]** follow the decisions at the end.

## Goal

Make the app **measurable, efficient, robust and deployable**, using real measurements rather than
guesses. Roadmap §35: *find an observed bottleneck, measure it, change one thing, measure again.*

At the end of V6 an owner can:
- deploy the app on a fresh machine by following one document;
- see P50/P95/P99 latency, error and retry rates, and cost per successful task in Admin;
- know the measured capacity of the app and what limits it;
- survive a provider rate limit or outage (fallback, or a clear message);
- back up and restore everything, with the restore actually tested;
- follow a runbook for common incidents.

V6 does **not** claim public-production readiness (roadmap §38). It produces a documented,
tested, modest single-server deployment.

## Where we start (V5, on `main`)

| Have | Use for V6 |
|---|---|
| `providers/models.toml` + `ModelRegistry` (capabilities per model, from the probe) | Becomes the routing registry: tasks → ordered model lists, checked against capabilities |
| `RetryPolicy` (bounded, Retry-After, never after the first token) | Extended with fallback to the next model only before the first token and before side effects |
| Groq rate-limit headers logged on every call | Per-model quota tracking (remaining tokens/requests, reset time) |
| `llm_calls`: tokens, TTFT, latency, attempts, status, kind, retrieval time | Source of P50/P95/P99, error and retry rates, cost; add route, fallback and prompt-version columns |
| Admin → Usage (p95 latency already) | Grows into Admin → Operations |
| `chat.turn_finished` trace per turn, `request_id`, structlog JSON | Monitoring and traces; log scan for sensitive data |
| `/health/live`, `/health/ready`, `doctor --live` | Health checks for deployment and monitoring |
| Compose stack (db, api, eval-worker, web/nginx), migrations on start, `restart: unless-stopped` | Base of the production compose file |
| Evaluations: answers, tools, memory (V3–V5) | Regression gate: every optimisation is re-checked against them |
| Security suites from V4/V5, isolation tests (404 for others) | Collected into one V6 security run |
| Fake provider | Load tests without quota (with simulated latency) |

Constraints that shape everything: Groq free tier (8000 TPM, 1000 requests/day per model), a laptop with
~7 GB RAM, no paid infrastructure required (roadmap §3.2).

## Design

### A. Routing and provider resilience (roadmap §36)

- **Tasks, not models:** each LLM use names a task: `chat`, `chat_tools`, `summary`, `rewrite`,
  `memory_extract`, `judge`. A route table (in `models.toml`) maps each task to an ordered list of models.
- **Capability check before routing:** a model is eligible only if it has what the task needs (tools,
  JSON schema, streaming) and the request fits its per-minute limit. A model is never chosen only for
  being cheaper (§36).
- **Fallback:** on 429 / 5xx / timeout / connection error, **before the first streamed token and before
  any tool side effect**, try the next eligible model. Never on 400/401/413. After a tool has run, no
  fallback (the turn ends with the usual error). Each attempt is recorded.
- **Quota tracking:** remaining tokens/requests and reset times from the headers, per model, in memory.
  A model known to be exhausted is skipped until its reset, so we don't waste a request on a sure 429.
- **No provider available:** a clear `service_busy` message with the retry time; the chat stays usable.
- **Second provider [owner Q3]:** none in V6 (Groq only). The registry keeps `provider` per model, so a REST adapter can be added later without changing callers.
- **Version records:** `llm_calls` gets `task`, `route_reason` (primary / fallback / skipped), and
  `prompt_version` (a short hash of the system prompt template and rules). Eval runs already record git
  commit and model.

### B. Measurement (roadmap §37)

Everything from `llm_calls` and a new lightweight `request_metrics` (method, route template, status,
duration; no content, no user id) written in batches.

- Admin → **Operations** page: P50/P95/P99 TTFT and total latency per task; retrieval, rerank and tool
  latency; error, retry and fallback rates; tokens; requests per minute; quota left per model.
- **Cost:** tokens × a dated price table (**[owner Q7]**). Cost per successful task = cost of all calls
  of a turn (incl. extraction, rewrite, retries) / turns that ended well.
- **Monitoring [owner Q4]:** the Operations page, structured logs and `/health/ready`; no Prometheus or Grafana.

### C. Optimisation (roadmap §37), measured, one change at a time

Step 0 measures first. Candidates, done only if the baseline shows they matter:
- **Tool schemas cost ~680 prompt tokens per turn** (`docs/providers.md`): send only the tools a turn
  can use, or shorter descriptions.
- Prompt/context reduction (history, evidence budget) checked against the answers evaluation.
- Caching safe repeated work: query embeddings (per process, content-keyed, no user data returned);
  business info. **Never** a cache of answers across users (§37).
- A smaller model for simple tasks (summary, rewrite) **only if** the probe and evals show it is as good.
- Embedder/reranker latency (threads, batch size) on this CPU.

Each change: before/after numbers + eval regression in `docs/eval/performance.md`.

### D. Load, reliability and security testing (roadmap §38)

- **Load tool:** our own small async HTTPX script (`backend/scripts/load_test.py`): logs in N test
  users, runs chats with SSE, reports P50/P95/P99, errors, throughput. No Locust/k6 (no new
  infrastructure needed for this size).
- **Against the fake provider** with realistic simulated TTFT and token speed: measures *our* app's
  capacity (DB pool, embedder, event loop) on this machine. **A small real-Groq run** shows the real
  ceiling (8000 TPM ≈ 2 chats/min) and checks that the rate limit is handled cleanly.
- **Fault tests:** bursts; rate-limit exhaustion; provider outage (fake fault modes); DB stopped and
  restarted mid-traffic; interrupted streams (client disconnect); long tool calls (timeout); large
  document ingestion; recovery after an API restart (stale streams finalised).
- **Security run:** every isolation test (conversations, documents, tickets, orders, memories), prompt
  injection through messages and documents, **a log and trace scan** for secrets, emails, phone and card
  numbers after a full e2e run, plus `pip-audit` / `npm audit` for known vulnerable dependencies.
- Targets set from the baseline, e.g. "20 concurrent chats on the fake provider with P95 app overhead
  under X ms" (set in step 0 from the baseline).

### E. Deployment and operations (roadmap §39) **[owner Q1, Q2, Q5]**

**Deploy-ready, not deployed.** The same files and steps must work on **this machine** and on **any
Linux VM/VPS with Docker** (x86-64 and ARM64, e.g. Oracle Always Free or a 4 GB VPS). Nothing is
deployed to a server in V6. §40.1 is proven by a **rehearsal on this machine**: a fresh clone, the
documented steps, the production compose, healthy stack, smoke test.

- `docker-compose.prod.yml` override: pinned image tags (git SHA), no DB port exposed, resource limits,
  log rotation, plain HTTP on a configurable port by default.
- **HTTPS is optional and off by default** (no domain now). A `https` compose profile with **Caddy** is
  prepared; `docs/domain-and-https.md` explains step by step where to get a free name (sslip.io/nip.io
  from the IP, DuckDNS, or a bought domain), how to point it at the server, open ports 80/443, switch the
  profile on and set `COOKIE_SECURE=true`. Not tested with a real certificate in V6 (stated as unverified).
- Multi-architecture: images build for both amd64 and arm64 (check every base image and Python wheel;
  embedder and reranker on ARM listed as unverified unless built under emulation).
- **Config per environment:** `.env.example` documents dev/prod; the app refuses to start in prod with
  dev defaults (dev DB password, `replace-me` key, `COOKIE_SECURE=false` behind HTTPS).
- **Secrets:** a `.env` outside git with restricted file permissions, plus support for `*_FILE`
  variables (Docker secrets). Never in images or logs (already tested; re-checked by the scan).
- **Migrations:** run once by the API on start (already). A deploy script backs up first, then migrates.
- **Deploy / upgrade / rollback scripts:** `scripts/deploy` builds tagged images, takes a backup,
  starts, waits for `/health/ready`, and rolls back to the previous tag if it fails. Rollback of a
  migration = restore the pre-deploy backup (documented; Alembic downgrades are not relied on).
- **Backup and restore:** `scripts/backup` (pg_dump of `assistant` + uploads volume, timestamped,
  checksummed) runs **automatically before every deploy/upgrade** and can be run by hand; no scheduled
  backups [owner Q5]. `scripts/restore` restores into a fresh stack. **Restore is tested**: an
  automated test restores into a throw-away stack and checks users, chats, documents and search.
  The docs show how to copy backups off the machine.
- `docs/deployment.md` (step by step from a blank machine: this PC, or any VM/VPS: install Docker,
  clone, configure `.env`, start, verify, upgrade, roll back) and `docs/operations.md` (runbook: provider
  down, quota exhausted, DB full, disk full, restore, rotate a key, add an admin).

### F. What V6 does not do

- Kubernetes, multiple API replicas, Redis, a separate vector DB, Langfuse/Prometheus by default (§41.7).
  The in-process rate limiter stays (single API process, decision #8); documented as a limit.
- Paid infrastructure as a requirement.
- A claim of public-production readiness.

## Increments (each runnable, tested, committed separately)

| # | Step | Tests / evidence |
|---|---|---|
| 0 | ✅ **Done 2026-12-02** (decision #91). **Baseline.** Re-probe Groq models and limits; fake-provider latency simulation; load script; first baseline (P50/95/99, bottlenecks) on this machine; `docs/eval/performance.md` | Probe (~15 requests); baseline numbers recorded |
| 1 | ✅ **Done** (decision #92). **Routing registry and fallback.** Tasks, route table, capability checks, fallback rules, quota tracking, "no provider available", `task`/`route_reason`/`prompt_version` columns. | Unit + respx: fallback on 429/5xx before first token only, never after a tool ran, never on 400/413; exhausted model skipped; capability mismatch never routed |
| 2 | ✅ **Done** (decision #93). **Measurement.** `request_metrics`, percentiles, cost table, Admin → Operations | Percentile maths, cost per successful task, admin-only, no content stored |
| 3 | ✅ **Done** (decision #94). **Optimisation** (one measured change at a time, from the step 0 bottlenecks) | Before/after numbers; answers/tools/memory evals show no regression |
| 4 | ✅ **Done** (decision #95; with step 5). **Load and fault tests** (fake + small real run) | Capacity and bottleneck report; DB-restart, outage, burst, disconnect, restart-recovery tests |
| 5 | ✅ **Done** (decision #95, `docs/v6-security.md`). **Security run**: isolation, injection, log/trace scan, dependency audit | All pass, or fixed; results in `docs/v6-security.md` |
| 6 | ✅ **Done** (decision #96; with step 7). **Production config and secrets**: prod compose, env checks, `*_FILE` secrets, optional Caddy `https` profile, amd64 + arm64 builds, `docs/domain-and-https.md` | Prod refuses dev defaults; secrets never printed; stack healthy; arm64 build checked |
| 7 | ✅ **Done** (decision #96). **Deploy, rollback, backup, restore** scripts and `docs/deployment.md`; rehearsal on this machine from a fresh clone | Restore tested into a fresh stack; a failed deploy rolls back; rehearsal passes |
| 8 | ✅ **Done**. **Docs:** `docs/v6-acceptance.md`, `docs/v6-architecture.md`, `docs/operations.md`, README, test matrix, `learning/v6/` | Acceptance review against §40 |

## Acceptance (roadmap §40) → where it is proven

| §40 | Criterion | Step |
|---|---|---|
| 1 | Deployed with documented steps | 6, 7 |
| 2 | Secrets outside source control | 6, 5 (scan) |
| 3 | Migrations and recovery documented | 7 |
| 4 | Load tests: capacity and bottlenecks | 0, 4 |
| 5 | P50/P95/P99 latency and error rates available | 2 |
| 6 | Routing tested | 1 |
| 7 | Cost per successful task estimated | 2 |
| 8 | Monitoring and useful traces | 2 |
| 9 | Backup and restore tested | 7 |
| 10 | Security and isolation tests pass | 5 |
| 11 | Limits and procedures documented | 8 |

## Risks

- **This laptop is not a server.** Load numbers measure this machine; the report says so and gives the
  bottleneck, not a promise for other hardware.
- **Free-tier ceiling dominates real throughput** (8000 TPM). Fallback across models spreads load but
  each model has its own small quota; the report shows both app capacity (fake) and real capacity (Groq).
- **Fallback changes answer quality.** Fallback models are only those that passed the evals for that task.
- **Memory pressure during tests.** Load tests and the backend suite never run together; the app stack
  is stopped before e2e (as in V4/V5).
- **Over-optimising.** Only changes a measurement asked for, each with an eval check.

## Owner decisions (2026-12-02)

1. **Deployment target.** **Not deployed in V6.** The app is made deploy-ready so it runs the same way
   on this machine and on any VM/VPS (cloud hosting undecided). Proven by a rehearsal on this machine.
2. **Domain and HTTPS.** No domain now and none needed. HTTPS is an optional, prepared profile;
   `docs/domain-and-https.md` records where to get a free name and every step to switch it on later.
3. **Second provider.** **Groq only**: fallback between Groq models (qwen → gpt-oss-20b); outages tested
   with the fake provider.
4. **Monitoring.** **In-app Admin → Operations plus structured logs**; no new monitoring containers.
5. **Backups.** **Before every deploy/upgrade only** (plus a manual command); restore is tested.
6. **Real-Groq quota for V6.** **About 250 requests in total**: probe ~15, small real load test ~40,
   evaluation regressions after optimisations ~150, fallback check ~10.
7. **Cost** (default, not asked separately): estimated with Groq's published paid-tier prices, looked up
   and dated in `docs/providers.md`; the free tier actually costs 0.
