# V6 acceptance review: optimisation and production readiness

Roadmap §35–§40, planned in `docs/v6-plan.md` (owner decisions 2026-12-02), decisions #91–#96. Built on
2026-12-02 on branches `v6/step-0-baseline` … `v6/step-8-docs`, then merged into `main`.

**Owner decisions applied:**
- the app is **deploy-ready but not deployed**, and runs the same on this machine and any VM/VPS;
- no domain yet (HTTPS is prepared and documented);
- Groq only, with fallback between Groq models;
- monitoring in the app;
- backups before deploys only;
- about 250 real Groq requests budgeted (**about 80 used**).

How it is built: `docs/v6-architecture.md`. Measurements: `docs/eval/performance.md`. Security run:
`docs/v6-security.md`. Operating it: `docs/deployment.md`, `docs/operations.md`, `docs/domain-and-https.md`.

## Roadmap §40 criteria

| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | The application can be deployed using documented steps | ✅ rehearsed | `docs/deployment.md` followed **from a fresh clone** of the pushed branch on this machine: `prod-init.sh` → edit settings → `deploy.sh` (36 s with cached layers) → admin via CLI → a real Groq chat (TTFT 650 ms). The rehearsal found and fixed a docs error (`ADMIN_EMAILS` accounts must be created with the CLI). Not deployed to a server (owner decision) |
| 2 | Secrets are managed outside source control | ✅ | Docker secrets in git-ignored `secrets/` (random DB password, Groq key), `deploy/production.env` without secrets; startup checks refuse dev passwords and a missing key; logs of the rehearsal, load and fault stacks scanned clean (`scan_logs.py`) |
| 3 | Database migrations and recovery procedures are documented | ✅ | Migrations run on API start, a failing one makes `deploy.sh` roll back, and downgrades are replaced by restoring the pre-deploy backup (`docs/deployment.md`). Recovery procedures in `docs/operations.md` |
| 4 | Load tests establish measured capacity and bottlenecks | ✅ measured | Baseline and step 3 (`docs/eval/performance.md`): capacity ~1.2 turns/s on this laptop with the fake LLM; bottleneck = the reranker (~0.8 s CPU per turn, one at a time). Two hidden bottlenecks were found and fixed: a DB connection held during the rerank, and unbounded concurrent reranks (OOM). Real ceiling: Groq free tier ~3–4 turns/min per model |
| 5 | P50/P95/P99 latency and error rates are available | ✅ | Admin → Operations: per task (TTFT, whole call, retrieval), per API route, per tool; error, retry and fallback rates. `test_operations.py`, browser test in `admin.spec.ts` |
| 6 | Model/provider routing is tested | ✅ | `test_routing.py` (unit + integration): fallback rules, capability checks, quota skipping, "service busy"; fault tests 3–4 (flaky provider: 8 of 30 turns answered by the fallback; outage: clean errors, then recovery); a real-Groq run where the fallback answered 3 of 9 turns after real 429s; the fallback model's quality measured with the answers eval |
| 7 | Cost per successful task can be estimated | ✅ | Groq paid-tier prices dated 2026-12-02 in `models.toml`; Admin → Operations shows cost per successful reply including rewrites, summaries, extraction and failures. Rehearsal: $0.000486 for one reply (qwen, 488 + 24 tokens). The free tier costs 0 |
| 8 | Monitoring and useful traces are available | ✅ | Operations page (30 s refresh, live quota, pool, memory), structured JSON logs with `request_id` and the per-turn trace, health endpoints. Runbook: what to watch and what to do (`docs/operations.md`) |
| 9 | Backup and restore have been tested | ✅ | `scripts/backup-restore-test.sh`: backup → **destroy stack and volumes** → empty stack → `restore.sh` → row counts, search results, file checksum, customer login and chat all match. The same run proved the automatic rollback of a broken release |
| 10 | Security and tenant-isolation tests pass | ✅ | New route-table tests (every admin route 403/401, every customer route 401 without a session, every id route 404 across customers with nothing changed, lists clean), INFO-level log test, all V1–V5 security suites, pip-audit and npm audit with no known vulnerabilities (`docs/v6-security.md`) |
| 11 | Known limitations and operational procedures are documented | ✅ | Below, and `docs/operations.md` |

## Verification (real results)

- **Backend:** 562 tests pass (389 + 173, run in parts because of this machine's memory; the live test
  deselected). Ruff clean.
- **Browser (e2e, fake LLM, real embedder):** 32 tests pass, including the new Operations page. The first run failed once: the e2e stack had fallback on, so `[fake:fail_once]` was answered by the fallback model instead of showing the error/Retry UI. Fallback is now off in that stack, as in the backend tests; routing has its own tests.
- **System tests:**
  - `scripts/fault-tests.sh`: all checks pass;
  - `scripts/backup-restore-test.sh`: all checks pass;
  - load runs in `docs/eval/perf/`.
- **HTTPS profile:** checked locally with `DOMAIN=localhost` (Caddy's own certificate):
  - http redirects to https (308);
  - HTTP/2;
  - the session cookie is `Secure; HttpOnly; SameSite=lax`;
  - authenticated requests work behind the proxy;
  - a foreign origin is refused (403).
- **ARM64:** the API image builds for `linux/arm64` (8 min under QEMU emulation). Run under emulation it reports `aarch64`, imports the app, and the embedder returns a 384-dimension vector with the reranker loaded. Not run on real ARM hardware.
- **Real Groq:** ~80 requests:
  - probe 14;
  - the fallback model's answers evaluation ~50;
  - rehearsal 1;
  - a 3-user real load run ~12 (9/9 replies, 3 answered by the fallback after real 429s).
- **Checks:** ruff, TypeScript, oxlint, production build.

## Bugs found and fixed in V6

1. A rerank inside the conversation lock held a DB connection: every request queued under load
   (listing chats took 5–12 s at P95).
2. Unbounded concurrent reranks OOM-killed the API once (1) was fixed.
3. Database outages surfaced as HTTP 500 (`socket.gaierror`, asyncpg shutdown errors, pool timeout).
4. A reply finishing during a database outage stayed "streaming" and blocked its chat for 5 minutes.
5. The fault-test harness recreated the API with default settings, so outage scenarios tested nothing.
6. Docs: `ADMIN_EMAILS` accounts can't self-register. Found by the rehearsal.
7. Scripts: a random-password pipeline aborted under `set -o pipefail` (SIGPIPE).

## Not verified

- **A real server.** The app is not deployed to a VM/VPS (owner decision); the steps are rehearsed on
  this machine only.
- **A real Let's Encrypt certificate.** There is no domain, so only Caddy's local certificate was used.
- **Running on ARM hardware.** The arm64 image was only built under emulation (see above).
- **Load numbers on a server.** All measurements are from this laptop (Docker VM with 3.8 GB RAM).
- **A long real-traffic period.** Fallback and quota handling were tested with a simulated provider and
  one small real run, not with hours of free-tier traffic.

## Known limits

- **One server, one API process.** The rate limiter, quota tracker and request-metrics buffer are
  in-process. A restart is a short outage (fault test 7): no zero-downtime deploys.
- **The reranker caps throughput** at ~1.2 turns/s on this machine and queues simultaneous users (40 at
  once wait ~30 s each). `RERANK_CANDIDATES=8` is the measured lever (−24% time, −1.8 points relevance).
- **The fallback model rarely cites sources** (27% vs 86%). It is fine for emergencies, not as a replacement.
- **Groq marks the default model `qwen/qwen3.8-27b` as a *preview* model, "not for production".** It
  may change or disappear.
- **Backups stay on the same machine** until someone copies them off. There is no schedule (owner decision).
- **No one-click full account deletion** (memories and chats can be deleted; `docs/operations.md`).
- **Windows:** the production scripts need Git Bash, and `chmod 600` on secret files has no effect on
  NTFS.

## For the owners to decide

- [ ] Where to host (`docs/deployment.md` works on any VM/VPS with Docker; 4 GB RAM recommended).
- [ ] A domain name and HTTPS before real customers use it (`docs/domain-and-https.md`).
- [ ] Stay on qwen (a Groq *preview* model) or switch the default model before going live, and whether
      the free tier's ~3–4 replies per minute per model are enough, or a paid plan is needed.
- [ ] Where backups are copied off the machine, and whether to add a schedule later.
- [ ] Privacy text and data-deletion process for your jurisdiction (e.g. India's DPDP Act).
