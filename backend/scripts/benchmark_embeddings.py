"""Benchmark the embedding model on this machine (roadmap §12.2, docs/v2-architecture.md §8).

Run in Docker:  docker compose --profile test run --rm tests python scripts/benchmark_embeddings.py
Measures load time, memory, throughput for ~350-token chunks, and query latency. Retrieval quality is
measured separately on the seed evaluation set.
"""

from __future__ import annotations

import json
import os
import resource
import statistics
import time

from app.embeddings.fastembed_impl import FastEmbedEmbedder

MODEL = os.environ.get("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
THREADS = int(os.environ.get("EMBEDDING_THREADS", "2"))
BATCH = int(os.environ.get("EMBEDDING_BATCH", "8"))


def rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def main() -> None:
    base_rss = rss_mb()
    t0 = time.perf_counter()
    emb = FastEmbedEmbedder(MODEL, cache_dir="/models", threads=THREADS)
    load_s = time.perf_counter() - t0
    after_load = rss_mb()

    sentence = "Items damaged in transit are refunded in full within fourteen days of delivery. "
    chunk = sentence * 20
    tokens = emb.count_tokens(chunk)
    chunks = [f"{i} {chunk}" for i in range(256)]
    t0 = time.perf_counter()
    emb.embed_documents(chunks, batch_size=BATCH)
    embed_s = time.perf_counter() - t0

    latencies = []
    for i in range(50):
        t0 = time.perf_counter()
        emb.embed_query(f"Can I get my money back for a broken lamp, order {i}?")
        latencies.append((time.perf_counter() - t0) * 1000)
    latencies.sort()

    print(
        json.dumps(
            {
                "model": MODEL,
                "threads": THREADS,
                "batch": BATCH,
                "cpu_count": os.cpu_count(),
                "load_s": round(load_s, 2),
                "rss_mb_before_load": base_rss,
                "rss_mb_after_load": after_load,
                "rss_mb_peak": rss_mb(),
                "chunk_tokens": tokens,
                "chunks": len(chunks),
                "chunks_per_s": round(len(chunks) / embed_s, 1),
                "query_ms_median": round(statistics.median(latencies), 1),
                "query_ms_p95": round(latencies[int(len(latencies) * 0.95) - 1], 1),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
