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
