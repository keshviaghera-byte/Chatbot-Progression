# Performance: load, latency and capacity (V6)

Roadmap §37–§38. Method: **measure, find the bottleneck, change one thing, measure again.**
Raw reports are in `docs/eval/perf/*.json` (one per run, written by `backend/scripts/load_test.py`).

## How to run

```
scripts\dev load --users 20 --turns 3 --kb-dir /kb --label my-run --out /results/my-run.json
scripts\dev load-down        # remove the load stack and its data
```

- A **separate compose project** (`docker-compose.load.yml`): its own database on disk, the production
  API image with the production memory limit (2 GB, one process). Stop the dev stack first on this machine.
- **Fake LLM with realistic timing** by default: `FAKE_TTFT_MS=450` (Groq qwen streams its first token
  after ~0.1–0.6 s, see `docs/providers.md`) and `FAKE_WORD_DELAY_MS=15`. So the numbers measure **our
  app** (database, embedder, reranker, event loop) without quota. `LOAD_PROVIDER=groq` uses real Groq.
- `--kb-dir /kb` uploads the 20 Kartivo knowledge-base files once and waits until they are indexed, so
  every turn does real hybrid retrieval and reranking.
- Each virtual user registers, creates a chat and sends `--turns` messages one after another, reading the
  SSE reply to the end; all users start at once (a burst) unless `--ramp-s` spreads them. After every turn
  it also lists its chats (`list_conversations_ms`: a cheap request, used to see if the server stays
  responsive).

Machine: Windows laptop, Docker Desktop VM with 12 CPUs visible and **3.8 GB RAM** for all containers.
The numbers describe this machine, not a server.

## Step 0 baseline (2026-12-02, commit after `ba1f96b`)

Default settings: hybrid retrieval, reranker `jina-reranker-v1-tiny-en` on 10 candidates with 2 threads,
evidence budget 1200 tokens, tools and memory off. Message: "What is your return policy for electronics?"

| Users at once | Turns | OK | Throughput (turns/s) | TTFT P50 / P95 / P99 (ms) | Total P50 / P95 / P99 (ms) | List chats P95 (ms) |
|---|---|---|---|---|---|---|
| 1 | 10 | 10 | 0.59 | 1434 / 1522 / 1541 | 1636 / 1727 / 1745 | 18 |
| 5 | 15 | 15 | 0.97 | 4251 / 5732 / 5754 | 4479 / 5986 / 6024 | 62 |
| 10 | 30 | 30 | 0.93 | 9214 / 10976 / 11004 | 9596 / 11525 / 11547 | 243 |
| 20 | 60 | 60 | 1.03 | 9758 / 17541 / 17876 | 15395 / 24233 / 24381 | **5029** |
| 40 | 120 | 120 | 1.18 | 15885 / 24916 / 30189 | 24012 / 32016 / 42279 | **11946** |

No errors at any level, but:

1. **Capacity is about 1 turn per second** and does not grow with users: everything above that queues.
2. **The time is spent in retrieval.** From `llm_calls` over all 237 turns: retrieval P50 **7.6 s**, P95
   9.3 s; the (fake) model's own TTFT P50 0.48 s. With one user, retrieval is ~1 s of the 1.4 s TTFT.
3. **Reranking is the cost inside retrieval** (measured in the API container): query embedding **11 ms**,
   reranking 10 candidates **~650 ms** per turn. Concurrent reranks share the CPU, so each takes longer.
4. **The whole server slows down under load:** listing chats (a single indexed query) takes 5 s at P95
   with 20 users and 12 s with 40. CPU-heavy reranks in many threads starve the event loop.
5. **Memory:** after the 40-user run the API used **1.93 GB of its 2 GB limit**. A second process loading
   the models in the same container was OOM-killed. Concurrent reranks of long texts each allocate large
   buffers, so more users means more memory: a crash risk.

Bottlenecks to work on in step 3, in order: reranking cost per turn, unbounded concurrent reranks (memory
and responsiveness), then whatever is next.

### Real provider ceiling

Groq free tier (re-probed 2026-12-02, `docs/providers.md`): **8000 tokens per minute and 1000 requests per
day per model**, separately for each model. A chat turn uses ~1.7k input tokens (measured above, with
evidence) plus the reply, so one model serves about **3–4 turns per minute**; a second model as fallback
roughly doubles that. Real capacity is therefore ~0.06 turns/s, far below the app's own ~1 turn/s: on the
free tier the provider quota, not the app, is the limit.

## Step 3: optimisation (2026-12-02), one change at a time

### 3a. Shorter reranker input: rejected

The reranker's cost grows with passage length (chunks are ~350 tokens). Measured with the retrieval
evaluation (122 cases, no LLM; `results/*-v6-rerank-*.json`):

| Reranker reads | hit@5 | MRR | sent_relevant | sent_recall | Retrieval P50 |
|---|---|---|---|---|---|
| whole passage (current) | 0.902 | 0.704 | **0.830** | **0.789** | 920 ms |
| first 800 characters | 0.839 | 0.622 | 0.705 | 0.667 | 527 ms |
| first 500 characters | 0.732 | 0.519 | 0.580 | 0.551 | 329 ms |
| top 8 instead of 10 | 0.884 | 0.705 | 0.813 | 0.780 | 704 ms |
| top 6 instead of 10 | 0.866 | 0.689 | 0.804 | 0.766 | 526 ms |

Truncating loses far more relevance than it saves time: rejected (`RERANK_MAX_CHARS` stays 0). Reranking
8 candidates is within the 0.02 regression limit for −24% time: **not adopted** as the default (quality
first; real traffic is capped by the provider long before the reranker), but documented as the first lever
if a server ever needs more turns per second (`RERANK_CANDIDATES=8`).

### 3b. Where the time and memory went under load

The step 0 symptoms (cheap requests waiting seconds, memory near the limit) had two causes:

1. **The rerank ran inside the conversation lock, holding its database connection.** The API's pool has
   5 + 5 connections; with 20 users each waiting for the reranker, every connection was held by a request
   that was only waiting for CPU, so listing chats waited for a free connection.
   **Fix:** the knowledge-base search runs before the lock, its read-only transaction is committed (the
   connection goes back to the pool), and only then is it reranked (`rag.prefetch_knowledge`).
   Attachments, which belong to the chat, are still read under the lock. Test:
   `test_no_database_connection_is_held_while_reranking`.
2. **Unbounded concurrent reranks.** Each concurrent rerank allocates its own buffers. With the pool no
   longer accidentally limiting them, 20 simultaneous reranks **ran the API out of memory (OOM kill, all
   60 turns failed: `perf/s3b-conc0-u20.json`)**. **Fix:** `RERANK_CONCURRENCY` (a thread limiter around
   the reranker).

| 20 users × 3 turns | Turns/s | TTFT P50 / P95 | Whole reply P95 | List chats P95 | API memory |
|---|---|---|---|---|---|
| step 0 code, no limit (`s3-conc0`) | 0.97 | 11.1 / 22.3 s | 30.6 s | 0.85 s | **1.98 GB of 2** |
| step 0 code, ≤ 2 reranks (`s3-conc2`) | 1.15 | 11.1 / 14.7 s | 18.7 s | 3.3 s | 0.98 GB |
| connection fix, no limit (`s3b-conc0`) | 0 | — | — | — | **OOM killed** |
| connection fix, ≤ 2 reranks × 2 threads | 1.19 | 15.2 / 15.7 s | 15.9 s | 0.047 s | 1.0 GB |
| **connection fix, 1 rerank × 4 threads** | **1.25** | 14.5 / 14.8 s | **15.0 s** | **0.056 s** | **0.73 GB** |

### 3c. Adopted (decision #94)

`RERANK_CONCURRENCY=1`, `RERANK_THREADS=0` (= min(4, CPU count)), connection released before reranking.

| | Step 0 baseline | After step 3 |
|---|---|---|
| 1 user, TTFT P50 | 1.43 s | **1.23 s** |
| 20 users, whole reply P95 | 24.2 s | **15.0 s** |
| 40 users, list chats P95 | 11.9 s | **0.066 s** |
| 40 users, API memory after the run | 1.93 GB | **0.72 GB** |
| 40 users, errors | 0 | 0 |
| Capacity (fake LLM, this machine) | ~1.0–1.2 turns/s | 1.22–1.25 turns/s |

Retrieval quality unchanged (`results/*-v6-step3-final.json`: hit@5 0.902, sent_relevant 0.830, MRR +0.004).
Evidence and prompts are identical, so no LLM evaluation was spent on this step.

**Remaining bottleneck:** the reranker, now one at a time: ~0.8 s of CPU per turn caps this machine at
~1.2 turns/s and makes waits grow linearly with simultaneous users (40 users at once: ~31 s each). That is
~70 turns per minute, about 20× what the Groq free tier allows (~3–4 per model per minute), so it is not the
limit in practice. On a server with more cores, raise `RERANK_CONCURRENCY` only together with the memory limit.

## Step 4: load and fault tests (2026-12-02)

`scripts/fault-tests.sh` (Git Bash) runs eight scenarios against the load stack with pass/fail checks;
reports in `perf/faults-*.json`. Final run: **all checks pass** after the fixes below.

| # | Scenario | Result |
|---|---|---|
| 1 | **Burst:** 40 users start at the same moment | 40/40 replies; TTFT P50 16 s / P95 28 s (queued behind the reranker, §3c); list chats P95 56 ms |
| 2 | **Per-user limit:** one user sends 26 messages in ~40 s (limit 10/min for the test) | 13 answered, **13 refused with 429**, no 5xx |
| 3 | **Flaky provider:** 30% of LLM calls fail with 503 before output | 28/30 replies; **8 answered by the fallback model**; 2 failed when both models failed (≈ 0.3², as expected), shown as an SSE error, never HTTP 5xx |
| 4 | **Provider outage**, then recovery | 0/10 succeed (none pretends to): 3 × `provider_unavailable`, then the models are paused and 7 × `service_busy` without calling them; `/health/ready` stays 200; after recovery 10/10 |
| 5 | **Postgres stopped for 15 s** during 10 users × 6 turns | during the outage clean **503**s (23) and `/health/ready` 503; the API does not restart; afterwards ready is 200 again, 10/10 new chats work, **no reply left "streaming"** |
| 6 | **Half the clients disconnect** mid-reply (10 users × 3, 60 ms per word) | 16 aborted turns all stored as `cancelled`, none left streaming; the others complete |
| 7 | **API restart** (`docker restart`) while 8 users are mid-reply | streams in progress end (client sees a dropped connection, 7 of 16 turns); none left streaming; 10/10 chats work right after. One API process means a restart is a short outage (no zero-downtime restart) |
| 8 | **Large upload during chat:** a 1.8 MB document (1,253 chunks) while 5 users chat | indexed in 288 s; chat keeps working, reply P95 4.1 → 6.1 s during ingestion (the embedder shares the CPU); a 3 MB text over `MAX_EXTRACTED_CHARS_KB` is refused in 2 s |

Long-running tool calls are covered by the existing tests (`test_tools.py::test_tool_timeout_and_crash_are_reported_not_fatal`,
`test_tools_security.py` timeouts): a tool over its `timeout_s` is reported as `timeout` and the reply goes on.

### Bugs found and fixed (decision #95)

1. **HTTP 500 during a database outage.** With the database container stopped, its host name no longer
   resolves (`socket.gaierror`). Errors raised while Postgres shuts down or starts (asyncpg
   `AdminShutdownError`, `CannotConnectNowError`, wrapped or raw) and a pool timeout also weren't treated as
   "database unavailable". They are now: `app/core/errors.py::is_connection_problem` walks the exception's
   cause chain, so they become **503 `db_unavailable`**, which is retryable. Tests: `unit/test_db_errors.py`,
   `test_resilience.py::test_an_unresolvable_database_host_is_503_not_500`.
2. **A reply finishing during the outage stayed "streaming"**, which blocks that chat with "a reply is
   already in progress" until the 5-minute stale release. The final save is now retried in the background
   (2, 4, 8, 16, 30 s). Test: `test_resilience.py::test_a_finished_reply_is_saved_after_the_database_comes_back`.
3. **A bug in the test itself:** `docker compose run loader` recreated the API with *default* settings
   before every run, so the provider-failure scenarios silently tested a healthy provider and "passed".
   The loader now runs with `--no-deps`, and each scenario checks its effect (fallback answers present,
   errors present).

### Real provider under load (2026-12-02, `perf/real-groq-u3.json`)

3 users × 3 turns at the same moment against **real Groq** (free tier), with the Kartivo knowledge base
(~1.6–1.9k input tokens per turn), fallback on. About 12 requests.

| | Result |
|---|---|
| Replies | **9/9 complete** |
| Answered by | qwen (primary) 6 · **gpt-oss-20b (fallback) 3**: qwen hit its 8000 tokens/minute limit and the router handed turns over |
| Throughput | 0.17 turns/s ≈ **10 turns per minute** across both models (the computed ceiling was ~3–4 per model) |
| TTFT P50 / P95 | 8.7 s / 17.1 s: turns wait for the per-minute token window |
| Whole reply P50 / P95 | 15.5 s / 22.1 s |

So on the free tier the provider, not the app, sets capacity. The fallback roughly doubles it, and beyond
that users wait instead of failing.
