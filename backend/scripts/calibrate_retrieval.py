"""Calibrate `retrieval_min_score` on the seed evaluation set with the real embedding model.

    MSYS_NO_PATHCONV=1 docker compose --profile test run --rm -v "$PWD/docs:/docs:ro" tests \
        python -m scripts.calibrate_retrieval /docs/eval/v2-seed.yaml

Indexes the fictional Acme knowledge base exactly like the pipeline (clean -> chunk -> embed), then for
every knowledge-base question reports the best score and whether the expected document ranks first.
Prints the threshold that best separates answerable from unanswerable questions (docs/embeddings.md).
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import yaml

from app.embeddings.fastembed_impl import FastEmbedEmbedder
from app.ingestion.chunking import chunk_pages
from app.ingestion.cleaning import clean_pages
from app.retrieval.search import Candidate
from tests.fixture_files import build

KB = {
    "Refund policy": "refund-policy.md",
    "Shipping faq": "shipping-faq.md",
    "Privacy policy": "privacy-policy.md",
    "Billing faq": "billing-faq.md",
}


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))  # vectors are normalised


def main(seed_path: str) -> None:
    emb = FastEmbedEmbedder("BAAI/bge-small-en-v1.5", cache_dir="/models", threads=2)
    files = build(Path(tempfile.mkdtemp()))
    chunks: list[Candidate] = []
    for title, name in KB.items():
        cleaned = clean_pages([{"page": None, "text": files[name].read_text(encoding="utf-8")}])
        for c in chunk_pages([(p.page, p.text) for p in cleaned.pages], count=emb.count_tokens):
            chunks.append(Candidate("knowledge_base", None, title, c.text, None, None, heading=c.heading))  # type: ignore[arg-type]
    vectors = emb.embed_documents([f"{c.heading}\n{c.text}" if c.heading else c.text for c in chunks])

    cases = yaml.safe_load(Path(seed_path).read_text(encoding="utf-8"))["cases"]
    rows = []
    for case in cases:
        if "attachment" in case["tags"] or "conflict" in case["tags"]:
            continue
        q = emb.embed_query(case["question"])
        scored = sorted(((cosine(q, v), c.title) for v, c in zip(vectors, chunks, strict=True)), reverse=True)
        best, top_title = scored[0]
        rows.append(
            {
                "id": case["id"],
                "answerable": case["answerable"],
                "best_score": round(best, 4),
                "top_title": top_title,
                "top_is_expected": top_title in case["expected_sources"] if case["answerable"] else None,
            }
        )
    answerable = [r["best_score"] for r in rows if r["answerable"]]
    unanswerable = [r["best_score"] for r in rows if not r["answerable"]]
    candidates = sorted({round(s, 2) for s in answerable + unanswerable})
    best_t, best_err = 0.5, 10**9
    for t in [x / 100 for x in range(30, 96)]:
        errors = sum(s < t for s in answerable) + sum(s >= t for s in unanswerable)
        if errors < best_err or (errors == best_err and abs(t - 0.6) < abs(best_t - 0.6)):
            best_t, best_err = t, errors
    print(json.dumps(rows, indent=2))
    print(
        json.dumps(
            {
                "chunks": len(chunks),
                "answerable_min": min(answerable),
                "unanswerable_max": max(unanswerable),
                "top1_accuracy": sum(1 for r in rows if r["top_is_expected"]) / len(answerable),
                "suggested_min_score": best_t,
                "misclassified_at_suggestion": best_err,
                "distinct_scores": len(candidates),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/docs/eval/v2-seed.yaml")
