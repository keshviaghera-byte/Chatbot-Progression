# Learning guide, V6: optimisation and production readiness

V1–V5 built features. V6 builds **confidence**: you can measure how the app behaves, see where it breaks,
make it faster without making it worse, and run it on a real server with procedures for when things go
wrong. Almost nothing in V6 is visible to a customer. All of it matters to whoever runs the app.

This guide builds on the earlier ones (`../v1/` to `../v5/`). Code pointers are **file + function name** on
`main`. The numbers come from `docs/eval/performance.md` and `docs/v6-acceptance.md`.

---

## Contents

1. [Measure first](#1-measure-first)
2. [Latency is a distribution: P50, P95, P99](#2-latency-is-a-distribution-p50-p95-p99)
3. [Load testing your own app](#3-load-testing-your-own-app)
4. [Finding the real bottleneck](#4-finding-the-real-bottleneck)
5. [One change at a time, with a quality check](#5-one-change-at-a-time-with-a-quality-check)
6. [Model routing and fallback](#6-model-routing-and-fallback)
7. [Cost per successful task](#7-cost-per-successful-task)
8. [Breaking things on purpose: fault tests](#8-breaking-things-on-purpose-fault-tests)
9. [Security as a whole-app property](#9-security-as-a-whole-app-property)
10. [From "runs on my laptop" to "deployable"](#10-from-runs-on-my-laptop-to-deployable)
11. [Backups you have actually restored](#11-backups-you-have-actually-restored)
12. [Lessons learned](#12-lessons-learned)
13. [How it's done in the real world](#13-how-its-done-in-the-real-world)
14. [Glossary](#14-glossary)
15. [Self-test](#15-self-test)

---

## 1. Measure first

Roadmap §35: *"Do not optimise blindly. Identify an observed bottleneck, measure it, change one thing, and
measure again."*

The temptation is to optimise what *looks* slow: the LLM call, a SQL query, the JSON parsing. V6 step 0
measured first instead. It found the real problem (§4) somewhere nobody would have guessed from the code:
**a database connection held while waiting for the CPU**.

Measuring needs three things:
- **a repeatable workload:** the load script, the same message, the same knowledge base;
- **an environment like production:** the production image, its 2 GB memory limit, one process;
- **numbers you keep:** every run is saved as JSON in `docs/eval/perf/`.

## 2. Latency is a distribution: P50, P95, P99

An average hides the users who wait. If 99 replies take 1 s and one takes 60 s, the average is 1.6 s.
Everyone looks fine, but one person gave up.

- **P50 (median):** half the requests were faster. This is the "typical" experience.
- **P95:** 1 in 20 requests was slower. This is the slow but common experience.
- **P99:** 1 in 100 was slower. These are the tail, and the angry users.

For chat, two latencies matter:
- **TTFT** (time to first token): how long until text starts appearing. People tolerate a long answer
  that starts quickly.
- **Whole reply:** until the last word.

Admin → Operations shows both, per task (`app/admin/operations.py`, using Postgres `percentile_cont`).

## 3. Load testing your own app

`backend/scripts/load_test.py` simulates *N* customers. Each registers, opens a chat and sends messages,
reading the streamed reply to the end, exactly like the browser. All of them start at once (a **burst**)
unless `--ramp-s` spreads them out.

Two design choices matter:

1. **A fake LLM with real timing** (`FAKE_TTFT_MS=450`, `FAKE_WORD_DELAY_MS=15`). Load-testing against
   Groq would only measure Groq's free-tier limit (~3–4 replies per minute per model) and burn the quota.
   The fake measures **our** app: database, embedder, reranker, event loop.
2. **A separate stack** (`docker-compose.load.yml`). Load tests never touch real data, and every run
   starts from the same state.

Both numbers are reported honestly: the app's capacity (~1.2 turns/s on this laptop) and the provider's
(~0.06 turns/s on the free tier). In practice **the provider is the limit**, and the report says so.

## 4. Finding the real bottleneck

The step 0 baseline showed three symptoms:
- capacity stuck at ~1 turn/s however many users;
- even **listing chats** (one cheap query) took 5–12 s under load;
- memory at 1.93 of 2 GB.

Following the time led to two causes:

1. **Reranking** (a cross-encoder reading the question with each of 10 passages) costs ~650 ms of CPU per
   turn. That's expected, it's real work.
2. The surprise: the rerank ran **inside the conversation lock, holding a database connection**. The pool
   has 10 connections. With 20 users waiting for the CPU, all 10 were held by requests that were only
   waiting. Every other request, even "list my chats", queued for a connection.

The fix wasn't "faster reranking". It was **give the connection back before the slow CPU work**
(`app/chat/rag.py` → `prefetch_knowledge`): search, commit the read-only transaction, then rerank.

The second lesson came right after. With the pool no longer **accidentally limiting** how many reranks ran
at once, 20 ran together, each allocating its own memory, and the API was **OOM-killed**. The old
bottleneck had been hiding a memory problem. Hence an explicit limit: `RERANK_CONCURRENCY=1` with up to 4
threads, which was both faster and smaller than the alternatives.

**Takeaway:** removing one bottleneck moves the load to the next component. Always re-measure everything,
not just the number you were improving.

## 5. One change at a time, with a quality check

Speed means nothing if answers get worse. Every optimisation was checked with the **retrieval evaluation**
from V3: 122 questions, no LLM, free.

- **Truncating** passages before reranking halved the time, but the share of questions that got the right
  evidence fell from 83% to 71%. **Rejected.**
- **Reranking 8 candidates instead of 10** cost −1.8 points, within the limit, for −24% time. Documented
  as a lever, **not adopted**: quality first, and the provider is the real limit anyway.
- **Connection release + concurrency limit:** quality identical (same evidence). **Adopted.**

## 6. Model routing and fallback

Groq's free tier gives **each model its own quota** (re-probed in step 0). So when the default model is
rate limited, another model can answer: that doubles real capacity. `app/providers/routing.py`:

- **Tasks, not models.** Each call says what it is for (`chat`, `summary`, `rewrite`, `memory_extract`,
  `judge`), and `models.toml [routes]` lists the models per task.
- **Capability checks.** A fallback must support what the request needs: tools, JSON, streaming, and the
  size limit. Never route to a model "because it's cheaper" if it can't do the job (roadmap §36).
- **Safe retry rules.**
  - Fall back only on 429/503/timeout, and only **before any output**.
  - Never after a tool ran in the turn.
  - Never in evaluations, which must measure one model.
  - Never for memory extraction, where gpt-oss followed the rules only 3 times out of 6.
- **Don't waste requests.** A model known to be out of quota is skipped until its reset (from the
  `x-ratelimit-*` headers and 429s). When everything is out, the user gets a clear "All AI models are busy"
  without the app even asking.

The fallback model was **evaluated before trusting it** (answers eval, 25 cases):
- correctness and abstention were as good as the default model's;
- but it adds citations only 27% of the time, against 86%.

So it's a good emergency answer, not a replacement. Write that down: it's a known trade-off, not a surprise.

## 7. Cost per successful task

Tokens × price, with three subtleties:
- **Count everything a reply caused:** query rewrites, summaries, memory extraction, failed attempts.
  These are "hidden" calls.
- **Divide by *successful* tasks.** Failed replies cost money too, so a high error rate makes every
  success more expensive.
- **Prices come from the provider's own page, with the date.** Third-party summaries disagreed with
  Groq's console by 2×. Free tier = $0 actually spent; the estimate shows what the same traffic would cost
  on a paid plan.

The same research found that the default model is marked **"preview, not for production"** by Groq.
That's a real finding for production readiness, recorded for the owners.

## 8. Breaking things on purpose: fault tests

`scripts/fault-tests.sh` runs eight scenarios against the load stack:
- a burst;
- one user over their limit;
- a flaky provider;
- a provider outage;
- **the database stopped mid-traffic**;
- users closing the tab mid-reply;
- **the API restarted mid-stream**;
- a large upload during chat.

They found two real bugs that no unit test had:

1. With the database container stopped, its *host name* stops resolving. That error (`socket.gaierror`)
   wasn't treated as "database unavailable", so users got a 500 instead of a clean 503.
2. A reply finishing exactly when the database blinked couldn't be saved. It stayed "streaming", which
   blocks that chat ("a reply is already in progress") for 5 minutes. Now the save is retried in the
   background.

They also found **a bug in the test itself**. `docker compose run` restarts its dependencies with *default*
settings, so the "provider outage" was silently undone before every run, and the scenario "passed".
**Always check that a failure test can fail.**

## 9. Security as a whole-app property

Earlier versions tested isolation feature by feature. V6 adds tests that walk **the whole route table**
(`tests/integration/test_v6_security.py`). That way a route added later without checks fails even if
nobody thought to test it:
- every admin route refuses customers and anonymous users;
- every customer route needs a session, except a short, explicit list of public ones;
- every route that takes an id answers 404 for another customer's id, and changes nothing.

Plus a **log scan**: chat text, passwords, cookies, card numbers and phone numbers must never appear in
the logs. It runs as a test (with INFO logging on) and as a script over real container logs
(`backend/scripts/scan_logs.py`). Finally, a dependency audit (pip-audit, npm audit) catches known
vulnerable libraries.

## 10. From "runs on my laptop" to "deployable"

What changed between `docker compose up` and a production deploy:

| Laptop | Production |
|---|---|
| `.env` with everything | `deploy/production.env` (settings) + `secrets/` files (Docker secrets) |
| dev password `assistant_dev_pw` | random 32 characters; the app **refuses to start** with a dev password (`app/core/prodcheck.py`) |
| image `:latest` | image tagged with the git commit, so rollback = start the previous tag |
| DB port open on localhost | no DB port at all |
| logs grow forever | rotated, 5 × 10 MB |
| HTTP | optional Caddy front with automatic HTTPS (when there is a domain) |

`scripts/deploy.sh` is the whole procedure as code:
1. build;
2. back up;
3. start (migrations run on start);
4. wait for `/health/ready`;
5. if it isn't healthy, **start the previous version again** and print how to restore the backup.

**Why no migration downgrades?** Writing and testing a downgrade for every migration is a lot of work that
is rarely right. "Restore the backup taken just before" always is.

## 11. Backups you have actually restored

A backup is only a hope until it has been restored. `scripts/backup-restore-test.sh`:
1. fills a throw-away production stack;
2. backs it up;
3. **destroys it, volumes and all**;
4. restores into an empty stack;
5. compares row counts, search results, a file's checksum, and a customer's login and chat.

It also deploys a deliberately broken release, to prove the automatic rollback works.

## 12. Lessons learned

- **Measure in production-like conditions.** The memory limit and the one-process setup *were* the bugs.
- **Bottlenecks hide each other.** Fixing the connection pool exposed the memory problem.
- **Quality gates make optimisation safe.** Without the retrieval eval, truncation would have looked like
  a free 2× speed-up.
- **Test the tests.** The outage scenario passed while testing nothing.
- **Write down the limits.** "Not tested on a real domain" and "not run on real ARM hardware" are as
  important as what passed.

## 13. How it's done in the real world

- **Metrics:** most teams use Prometheus + Grafana (or Datadog, New Relic) and OpenTelemetry traces. V6
  keeps numbers in Postgres and an admin page, which is enough for one server (decision #93). The roadmap
  warns against overlapping observability platforms before there's a need.
- **Load testing:** k6, Locust and Gatling are the usual tools. A 300-line HTTPX script was enough here,
  and it speaks SSE exactly like the browser.
- **Deployment:** containers on a VM with Compose is common for small apps. Bigger ones use Kubernetes,
  ECS or Cloud Run, plus managed Postgres with point-in-time recovery. Kubernetes is explicitly not a
  default here (roadmap §39).
- **Secrets:** Docker secrets are the step above `.env`. Next come Vault, AWS Secrets Manager or SOPS.
- **Chaos engineering:** Netflix's Chaos Monkey made "break things on purpose" famous. The fault tests are
  a tiny, deterministic version of the same idea.

## 14. Glossary

- **P50/P95/P99:** the latency below which 50/95/99% of requests fall.
- **TTFT:** time to first token.
- **Throughput:** completed work per second (turns/s).
- **Bottleneck:** the component that limits throughput or latency.
- **Connection pool:** a fixed set of open database connections shared by requests.
- **OOM kill:** the kernel stopping a process that exceeds its memory limit.
- **Fallback:** another model answering when the requested one can't.
- **Circuit breaker:** pausing calls to a failing dependency for a while (here: 30 s after 3 failures).
- **Docker secret:** a file mounted into a container at `/run/secrets/`, kept out of env vars and images.
- **Rollback:** going back to the previous working version.
- **RPO/RTO:** how much data you can lose (time since the last backup) and how long a restore takes.

## 15. Self-test

1. Why is the average a bad latency summary for a chat app? What does P99 tell you that P50 doesn't?
2. The load test uses a fake LLM. What does that measure, and what doesn't it?
3. Explain, in two sentences, why "list my chats" was slow when 20 people were chatting.
4. Why did the API run out of memory *after* the connection fix, and not before?
5. Name two conditions under which the router must **not** fall back to another model, and why.
6. A reply cost $0.002 and 10% of replies fail. What is the cost per *successful* reply?
7. The outage fault test passed, but the outage never happened. How would you make that test unable to
   pass by accident?
8. Why does `deploy.sh` take a backup instead of supporting Alembic downgrades?
9. What does the restore test compare, and why is "the restore command finished" not enough?
10. List three things that are still *not* verified at the end of V6.
