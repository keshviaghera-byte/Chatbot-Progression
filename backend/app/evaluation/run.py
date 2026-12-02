"""Retrieval evaluation on the Kartivo set (V3 step 1, roadmap §20–21).

    ./scripts/dev.sh eval [--label NAME] [--compare latest|FILE] [--fail-on-regression]

1. Creates (or wipes) the `assistant_eval` database and migrates it. Dev and test data are never touched.
2. Starts the real app against it, uploads the 20 Kartivo documents through the admin API and lets the
   real ingestion runner extract, clean, chunk and embed them (real bge model).
3. Runs every dataset case through the real knowledge-base search, the same way a chat turn does
   (including V2's short-follow-up rule), then `select_evidence` to see what would reach the model.
4. Saves scores, per-case details and the full configuration to docs/eval/results/, prints a report,
   and optionally compares with an earlier run.

No LLM is called: this costs no Groq quota.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from app.admin.ids import DEFAULT_ORG_ID
from app.admin.runtime import RuntimeSettings, technique_config
from app.chat.rag import SHORT_QUERY_WORDS
from app.core.config import Settings
from app.db.models import Document, DocumentChunk, Membership, User
from app.evaluation import kb as kb_mod
from app.evaluation.dataset import Case, load_cases, load_subset, validate
from app.evaluation.metrics import (
    KS,
    NDCG_K,
    Hit,
    covered_quotes,
    doc_hit,
    evidence_recall,
    first_relevant_rank,
    mean,
    ndcg,
    percentile,
    reciprocal_rank,
)
from app.main import create_app
from app.providers.fake import FakeProvider
from app.retrieval import search

BACKEND_DIR = Path(__file__).resolve().parents[2]
DOCS = Path(os.environ.get("EVAL_DOCS_DIR", "/docs"))
KARTIVO = DOCS / "eval" / "kartivo"
RESULTS = DOCS / "eval" / "results"
SEARCH_K = max(KS)
REGRESSION_DROP = 0.02  # a summary metric falling by more than this is flagged
ADMIN_EMAIL = "eval-admin@kartivo.example"


# ------------------------------------------------------------------ database and app


def eval_database_url(settings: Settings) -> str:
    url = os.environ.get("EVAL_DATABASE_URL") or re.sub(
        r"/[^/]+$", "/assistant_eval", settings.test_database_url
    )
    if not url.endswith("/assistant_eval"):
        raise SystemExit(f"Refusing to use a database not named assistant_eval: {url}")
    if settings.database_password is not None:  # V6: the password may come from a secret file
        from sqlalchemy.engine import make_url

        parsed = make_url(url)
        if not parsed.password:
            url = parsed.set(password=settings.database_password.get_secret_value().strip()).render_as_string(
                hide_password=False
            )
    return url


async def reset_database(url: str) -> None:
    server, name = url.rsplit("/", 1)
    admin = create_async_engine(f"{server}/postgres", isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name})
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
    finally:
        await engine.dispose()
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    await asyncio.to_thread(command.upgrade, cfg, "head")


@dataclass(frozen=True)
class KbFile:
    filename: str
    path: Path
    title: str | None = None  # set when the title must match a live document's (admin test sets)


async def index_kb(app: Any, files: list[KbFile]) -> dict[str, Any]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://eval") as client:
        resp = await client.post(
            "/api/auth/register", json={"email": ADMIN_EMAIL, "password": "eval only 1234"}
        )
        resp.raise_for_status()
        async with app.state.db.sessionmaker() as db:
            uid = await db.scalar(select(User.id).where(User.email == ADMIN_EMAIL))
            await db.execute(update(Membership).where(Membership.user_id == uid).values(role="admin"))
            await db.commit()
        for f in files:
            resp = await client.post(
                "/api/admin/documents",
                files={"file": (f.filename, f.path.read_bytes(), "application/octet-stream")},
            )
            if resp.status_code != 202:
                raise SystemExit(f"Upload of {f.filename} failed: {resp.status_code} {resp.text}")
            if f.title and resp.json()["title"] != f.title:
                resp = await client.patch(
                    f"/api/admin/documents/{resp.json()['id']}", json={"title": f.title}
                )
                resp.raise_for_status()
    started = time.perf_counter()
    while await app.state.runner.process_next():
        pass
    async with app.state.db.sessionmaker() as db:
        docs = (await db.scalars(select(Document).where(Document.kind == "knowledge_base"))).all()
        failed = [
            f"{d.title}: {getattr(d, 'status', '?')} {getattr(d, 'error_code', '')}"
            for d in docs
            if not d.indexed_at
        ]
        if failed:
            raise SystemExit("Indexing failed:\n  " + "\n  ".join(failed))
        chunks = await db.scalar(select(func.count()).select_from(DocumentChunk))
        versions = sorted({d.index_version for d in docs if getattr(d, "index_version", None)})
    return {
        "documents": len(docs),
        "chunks": chunks,
        "index_s": round(time.perf_counter() - started, 1),
        "index_versions": versions,
    }


# ------------------------------------------------------------------ running the cases


async def follow_up_queries(
    cases: list[Case], mode: str, history_turns: int = 4
) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Search text per follow-up case: the ideal rewrite ("standalone"), an LLM rewrite ("llm", real Groq,
    falling back to the V2 rule when it fails), or nothing ("v2": run_case applies the V2 rule)."""
    follow = [c for c in cases if c.history]
    if mode == "standalone":
        return {c.id: c.standalone for c in follow if c.standalone}, None
    if mode != "llm":
        return {}, None
    from app.providers.registry import ModelRegistry, build_provider
    from app.retrieval.rewrite import rewrite_query

    env = Settings()
    provider = build_provider(env)
    if provider is None:
        raise SystemExit("Query rewriting needs GROQ_API_KEY in .env")
    registry = ModelRegistry.load(default_override=env.default_model)
    model = registry.get(registry.default_model)
    queries, details, tokens = {}, [], 0
    try:
        for c in follow:
            r = await rewrite_query(
                provider,
                model,
                [(t.role, t.content) for t in c.history],
                c.question,
                max_turns=history_turns,
            )
            if r is not None:
                queries[c.id] = r.query
                tokens += (r.usage.total_tokens or 0) if r.usage else 0
            details.append({"id": c.id, "rewrite": r.query if r else None, "ms": r.ms if r else None})
            if env.provider != "fake":
                await asyncio.sleep(1)  # stay well inside the free tier's per-minute limits
    finally:
        await provider.aclose()
    print(f"\nLLM rewrites ({model.id}):")
    for d in details:
        print(f"  {d['id']:<30} {d['rewrite'] or '(failed: V2 rule used)'}")
    return queries, {"model": model.id, "total_tokens": tokens, "rewrites": details}


def search_query(case: Case, mode: str = "v2") -> str:
    """What V2 searches for: the message, plus the previous user message for a short follow-up.

    mode "standalone" uses the case's ideal rewrite instead (an upper bound for query rewriting).
    """
    if mode == "standalone" and case.standalone:
        return case.standalone
    if case.history and len(case.question.split()) <= SHORT_QUERY_WORDS:
        previous = next((t.content for t in reversed(case.history) if t.role == "user"), None)
        if previous:
            return f"{previous}\n{case.question}"
    return case.question


async def run_case(
    app: Any,
    case: Case,
    reranker: Any = None,
    rerank_n: int = SEARCH_K,
    query: str | None = None,
) -> dict[str, Any]:
    runtime = app.state.runtime.current
    embedder = app.state.embedder
    query = query or search_query(case)
    t0 = time.perf_counter()
    vec = await asyncio.to_thread(embedder.embed_query, query)
    t1 = time.perf_counter()
    async with app.state.db.sessionmaker() as db, db.begin():
        candidates = await search.search_knowledge_base(
            db,
            organization_id=DEFAULT_ORG_ID,
            query_vec=vec,
            model=embedder.name,
            k=SEARCH_K,
            mode=runtime.retrieval_mode,
            query_text=query,
            candidates=runtime.hybrid_candidates,
            rrf_k=runtime.rrf_k,
        )
    t2 = time.perf_counter()
    if reranker is not None:
        head = await asyncio.to_thread(reranker.rerank, query, candidates[:rerank_n])
        candidates = head + [replace(c, rank=len(head) + i + 1) for i, c in enumerate(candidates[rerank_n:])]
    t3 = time.perf_counter()
    hits = [Hit(c.rank or i + 1, c.title, c.text, c.score) for i, c in enumerate(candidates)]
    evidence = search.select_evidence(
        attachment_candidates=[],
        kb_candidates=candidates[: runtime.retrieval_top_k],
        runtime=runtime,
        available_tokens=runtime.evidence_budget_tokens,
        query=query,
    )
    sent = [
        Hit(s.candidate.rank or 0, s.candidate.title, s.candidate.text, s.candidate.score)
        for s in evidence.sources
    ]
    best = max((h.score or 0 for h in hits), default=0.0)
    row: dict[str, Any] = {
        "id": case.id,
        "tags": sorted(case.tags),
        "answerable": case.answerable,
        "query": query,
        "best_score": best,
        "above_threshold": sum(
            (h.score or 0) >= runtime.retrieval_min_score for h in hits[: runtime.retrieval_top_k]
        ),
        "sent": [{"rank": h.rank, "title": h.title, "score": h.score} for h in sent],
        "sent_tokens": sum(s.tokens for s in evidence.sources),
        "top5": [
            {"rank": h.rank, "title": h.title, "score": h.score, "relevant": bool(covered_quotes(case, h))}
            for h in hits[:5]
        ],
        "embed_ms": round((t1 - t0) * 1000, 1),
        "search_ms": round((t2 - t1) * 1000, 1),
        "rerank_ms": round((t3 - t2) * 1000, 1),
        "best_rerank_score": max(
            (c.rerank_score for c in candidates if c.rerank_score is not None), default=None
        ),
    }
    if case.answerable:
        row.update(
            {
                "first_relevant_rank": first_relevant_rank(case, hits),
                "reciprocal_rank": round(reciprocal_rank(case, hits), 4),
                "ndcg": round(ndcg(case, hits), 4),
                **{f"hit@{k}": any(h.rank <= k and covered_quotes(case, h) for h in hits) for k in KS},
                **{f"recall@{k}": round(evidence_recall(case, hits, k), 4) for k in KS},
                "doc_hit@5": doc_hit(case, hits, 5),
                "sent_recall": round(evidence_recall(case, sent, 10**6), 4),
                "sent_relevant": any(covered_quotes(case, h) for h in sent),
            }
        )
    else:
        row["abstains"] = row["above_threshold"] == 0  # nothing passes the threshold → "not found" path
    return row


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ans = [r for r in rows if r["answerable"]]
    unans = [r for r in rows if not r["answerable"]]
    latency = [r["embed_ms"] + r["search_ms"] + r.get("rerank_ms", 0) for r in rows]
    out: dict[str, Any] = {"cases": len(rows), "answerable": len(ans), "unanswerable": len(unans)}
    for k in KS:
        out[f"hit@{k}"] = mean([float(r[f"hit@{k}"]) for r in ans])
    for k in KS:
        out[f"recall@{k}"] = mean([r[f"recall@{k}"] for r in ans])
    out["mrr"] = mean([r["reciprocal_rank"] for r in ans])
    out[f"ndcg@{NDCG_K}"] = mean([r["ndcg"] for r in ans])
    out["doc_hit@5"] = mean([float(r["doc_hit@5"]) for r in ans])
    out["sent_recall"] = mean([r["sent_recall"] for r in ans])
    out["sent_relevant"] = mean([float(r["sent_relevant"]) for r in ans])
    out["false_not_found"] = mean([float(r["above_threshold"] == 0) for r in ans])
    out["abstain_rate"] = mean([float(r["abstains"]) for r in unans])
    out["sent_tokens_avg"] = mean([float(r["sent_tokens"]) for r in rows])
    out["latency_ms_p50"] = percentile(latency, 50)
    out["latency_ms_p95"] = percentile(latency, 95)
    out["threshold"] = threshold_report([r["best_score"] for r in ans], [r["best_score"] for r in unans])
    if all(r.get("best_rerank_score") is not None for r in rows):
        out["rerank_separation"] = separation(
            [r["best_rerank_score"] for r in ans], [r["best_rerank_score"] for r in unans]
        )
    return out


def separation(answerable: list[float], unanswerable: list[float]) -> dict[str, Any]:
    """Fewest answerable/unanswerable errors for any cut-off on the reranker's best score (any scale)."""
    if not answerable or not unanswerable:
        return {}
    cuts = sorted(set(answerable + unanswerable))
    best = min(((sum(s < c for s in answerable) + sum(s >= c for s in unanswerable)), c) for c in cuts)
    return {
        "misclassified_best_cut": best[0],
        "best_cut": round(best[1], 4),
        "cases": len(answerable) + len(unanswerable),
    }


def threshold_report(answerable: list[float], unanswerable: list[float]) -> dict[str, Any]:
    """How well the best score separates answerable from unanswerable questions (docs/embeddings.md)."""
    if not answerable or not unanswerable:
        return {}
    best_t, best_err = None, None
    for t in [x / 100 for x in range(30, 96)]:
        errors = sum(s < t for s in answerable) + sum(s >= t for s in unanswerable)
        if best_err is None or errors < best_err:
            best_t, best_err = t, errors
    return {
        "answerable_best_min": round(min(answerable), 4),
        "answerable_best_p10": percentile(answerable, 10),
        "unanswerable_best_max": round(max(unanswerable), 4),
        "unanswerable_best_median": percentile(unanswerable, 50),
        "suggested_min_score": best_t,
        "misclassified_at_suggestion": best_err,
    }


def by_tag(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        for t in r["tags"]:
            groups[t].append(r)
    out = {}
    for tag, rs in sorted(groups.items()):
        ans = [r for r in rs if r["answerable"]]
        out[tag] = {
            "n": len(rs),
            "hit@5": mean([float(r["hit@5"]) for r in ans]),
            "recall@5": mean([r["recall@5"] for r in ans]),
            "mrr": mean([r["reciprocal_rank"] for r in ans]),
            "sent_recall": mean([r["sent_recall"] for r in ans]),
            "abstain_rate": mean([float(r["abstains"]) for r in rs if not r["answerable"]]),
        }
    return out


# ------------------------------------------------------------------ reporting


def sha(*paths: Path) -> str:
    h = hashlib.sha1()
    for p in paths:
        for f in sorted(p.rglob("*")) if p.is_dir() else [p]:
            if f.is_file():
                h.update(f.name.encode() + f.read_bytes())
    return h.hexdigest()[:12]


def fmt(v: Any) -> str:
    return "—" if v is None else f"{v:.3f}" if isinstance(v, float) else str(v)


SUMMARY_ORDER = [
    "hit@1", "hit@3", "hit@5", "hit@20", "recall@5", "recall@20", "mrr", f"ndcg@{NDCG_K}", "doc_hit@5",
    "sent_relevant", "sent_recall", "false_not_found", "abstain_rate", "sent_tokens_avg", "latency_ms_p50",
    "latency_ms_p95",
]  # fmt: skip
LOWER_IS_BETTER = {"false_not_found", "sent_tokens_avg", "latency_ms_p50", "latency_ms_p95"}
NO_REGRESSION_CHECK = {"latency_ms_p50", "latency_ms_p95", "sent_tokens_avg"}


def print_report(result: dict[str, Any]) -> None:
    s, cfg, run, idx = result["summary"], result["config"], result["run"], result["index"]
    print(f"\nRun {run['label']}  ·  commit {run['git_commit']}  ·  {run['started_at']}")
    print(
        f"Index: {idx['documents']} documents, {idx['chunks']} chunks  ·  top_k {cfg['retrieval_top_k']}  "
        f"min_score {cfg['retrieval_min_score']}  mode {cfg['retrieval_mode']}"
    )
    print(f"Cases: {s['cases']} ({s['answerable']} answerable, {s['unanswerable']} unanswerable)\n")
    for key in SUMMARY_ORDER:
        print(f"  {key:<16} {fmt(s.get(key))}")
    print("\nBy tag (answerable cases)          n   hit@5  recall@5   mrr   sent_recall  abstain")
    for tag, m in result["by_tag"].items():
        print(f"  {tag:<30} {m['n']:>3}   {fmt(m['hit@5']):>5}  {fmt(m['recall@5']):>7}  {fmt(m['mrr']):>5}"
              f"  {fmt(m['sent_recall']):>10}  {fmt(m['abstain_rate']):>7}")  # fmt: skip
    worst = sorted(
        (r for r in result["cases"] if r["answerable"]),
        key=lambda r: (r["reciprocal_rank"], r["recall@20"], r["best_score"]),
    )[:10]
    print("\nWorst 10 answerable cases (read these; see review-checklist.md B)")
    for r in worst:
        top = ", ".join(f"{t['rank']}:{t['title']}{'*' if t['relevant'] else ''}" for t in r["top5"][:3])
        print(f"  {r['id']:<36} first relevant: {fmt(r['first_relevant_rank']):>3}   top3: {top}")
    th = s.get("threshold") or {}
    if th:
        print(
            f"\nThreshold check (best score per question): answerable min {th['answerable_best_min']}, "
            f"p10 {th['answerable_best_p10']}; unanswerable median {th['unanswerable_best_median']}, "
            f"max {th['unanswerable_best_max']}. Fewest errors at min_score {th['suggested_min_score']} "
            f"({th['misclassified_at_suggestion']} misclassified)."
        )
    sep = s.get("rerank_separation") or {}
    if sep:
        print(
            f"Reranker score as a not-found signal: best cut {sep['best_cut']} misclassifies "
            f"{sep['misclassified_best_cut']} of {sep['cases']} cases."
        )
    leaks = [r["id"] for r in result["cases"] if not r["answerable"] and not r["abstains"]]
    if leaks:
        print(f"\nUnanswerable cases with passages above the threshold ({len(leaks)}): {', '.join(leaks)}")


def compare_results(result: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    """Metric changes and cases gained or lost at hit@5 (used by the CLI report and the admin API)."""
    metrics = []
    for key in SUMMARY_ORDER:
        new, old = result["summary"].get(key), previous["summary"].get(key)
        if new is None or old is None:
            continue
        delta = new - old
        worse = delta > 0 if key in LOWER_IS_BETTER else delta < 0
        regression = key not in NO_REGRESSION_CHECK and worse and abs(delta) > REGRESSION_DROP
        metrics.append(
            {
                "metric": key,
                "old": old,
                "new": new,
                "delta": round(delta, 4),
                "better": (not worse) and delta != 0,
                "regression": regression,
            }
        )
    old_rows = {r["id"]: r for r in previous["cases"]}
    lost = [
        r["id"]
        for r in result["cases"]
        if r["answerable"] and r.get("hit@5") is False and old_rows.get(r["id"], {}).get("hit@5")
    ]
    gained = [
        r["id"]
        for r in result["cases"]
        if r["answerable"] and r.get("hit@5") and old_rows.get(r["id"], {}).get("hit@5") is False
    ]
    return {
        "metrics": metrics,
        "regressions": [m["metric"] for m in metrics if m["regression"]],
        "lost_at_hit5": lost,
        "gained_at_hit5": gained,
    }


def compare(result: dict[str, Any], previous: dict[str, Any]) -> list[str]:
    old_run = previous["run"]
    print(f"\nCompared with {old_run['label']} ({old_run['started_at']}, commit {old_run['git_commit']})")
    c = compare_results(result, previous)
    for m in c["metrics"]:
        flag = "  ← REGRESSION" if m["regression"] else ""
        print(f"  {m['metric']:<16} {fmt(m['old']):>8} → {fmt(m['new']):>8}  ({m['delta']:+.3f}){flag}")
    print(f"  cases newly missing at hit@5: {', '.join(c['lost_at_hit5']) or 'none'}")
    print(f"  cases newly found at hit@5:   {', '.join(c['gained_at_hit5']) or 'none'}")
    return c["regressions"]


def load_previous(spec: str) -> dict[str, Any]:
    if spec == "latest":
        # Answer-quality runs (dev.sh answers) share the folder but have no retrieval metrics.
        files = sorted(f for f in RESULTS.glob("*.json") if "-answers-" not in f.name)
        if not files:
            raise SystemExit("No earlier results to compare with.")
        path = files[-1]
    else:
        # Accept a bare file name, "results/<name>" (from docs/eval/) or "docs/eval/results/<name>".
        candidates = [Path(spec), DOCS / "eval" / spec, RESULTS / spec, RESULTS / Path(spec).name]
        path = next((p for p in candidates if p.is_file()), None)
        if path is None:
            raise SystemExit(f"Results file not found: {spec} (looked in {RESULTS})")
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ one evaluation (CLI and admin jobs)


async def no_progress(phase: str, done: int, total: int) -> None:
    return None


def apply_techniques(app: Any, techniques: dict[str, Any] | None) -> RuntimeSettings:
    """Run the evaluation with these technique settings (V3.5): validated like an admin save's fields."""
    store = app.state.runtime
    if techniques:
        store.current = RuntimeSettings.model_validate({**store.current.model_dump(), **techniques})
    return store.current


def kartivo_files(tmp: Path) -> list[KbFile]:
    return [KbFile(doc.filename, path) for doc, path in kb_mod.build(KARTIVO / "kb", tmp / "kb")]


def kartivo_cases() -> list[Case]:
    cases = load_cases(KARTIVO / "dataset.yaml")
    problems = validate(cases, KARTIVO / "kb", load_subset(KARTIVO / "judge-subset.yaml"))
    if problems:
        raise DatasetProblems(problems)
    return cases


class DatasetProblems(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("Dataset problems (fix them before evaluating):\n  " + "\n  ".join(problems))
        self.problems = problems


async def evaluate_retrieval(
    cases: list[Case],
    files_for: Any,
    *,
    label: str,
    techniques: dict[str, Any] | None = None,
    query_mode: str | None = None,
    rerank_model: str | None = None,
    progress: Any = no_progress,
    dataset: dict[str, Any] | None = None,
    rerank_chars: int | None = None,
) -> dict[str, Any]:
    """Index the documents into the throw-away `assistant_eval` database, run every case through search and
    selection with these technique settings, and return the result document (run, config, summary, cases).

    `files_for(tmp)` returns the KbFiles to upload. `query_mode` None follows `query_rewrite_enabled`.
    """
    base = Settings()
    url = eval_database_url(base)
    started_at = datetime.now(UTC)
    await progress("preparing", 0, len(cases))
    await reset_database(url)
    tmp = Path(tempfile.mkdtemp(prefix="eval-"))
    settings = Settings(
        _env_file=None,
        env="test",
        provider="fake",
        database_url=url,
        log_level="WARNING",
        ingest_enabled=False,
        storage_dir=str(tmp / "uploads"),
        uploads_min_free_mb=0,
        login_rate_per_minute=1000,
        register_rate_per_minute=1000,
        rerank_model=base.rerank_model,
        rerank_max_chars=base.rerank_max_chars if rerank_chars is None else rerank_chars,
    )
    app = create_app(settings, provider=FakeProvider(chunk_delay_s=0))
    async with app.router.lifespan_context(app):
        if app.state.embedder is None:
            raise SystemExit("The embedding model did not load.")
        runtime = apply_techniques(app, techniques)
        await progress("indexing", 0, len(cases))
        index = await index_kb(app, files_for(tmp))
        reranker = app.state.reranker if runtime.rerank_enabled else None
        if rerank_model:
            from app.retrieval.rerank import CrossEncoderReranker

            reranker = await asyncio.to_thread(
                CrossEncoderReranker, rerank_model, cache_dir=os.environ.get("RERANK_CACHE_DIR"), threads=2
            )
        mode = query_mode or ("llm" if runtime.query_rewrite_enabled else "v2")
        await progress("rewriting" if mode == "llm" else "searching", 0, len(cases))
        queries, rewrite_info = await follow_up_queries(cases, mode, runtime.query_rewrite_history_turns)
        rows = []
        for n, c in enumerate(cases, start=1):
            rows.append(await run_case(app, c, reranker, runtime.rerank_candidates, queries.get(c.id)))
            await progress("searching", n, len(cases))
        config = {
            **technique_config(runtime),
            "rerank_model": getattr(reranker, "name", None),
            "rerank_candidates": runtime.rerank_candidates if reranker else None,
            "rerank_max_chars": getattr(reranker, "max_chars", None),
            "search_k": SEARCH_K,
            "embedding_model": app.state.embedder.name,
            "chunk_target_tokens": settings.chunk_target_tokens,
            "chunk_overlap_tokens": settings.chunk_overlap_tokens,
            "chunk_max_tokens": settings.chunk_max_tokens,
            "follow_up_rule": f"prepend previous user message when <= {SHORT_QUERY_WORDS} words",
            "query_mode": mode,
            "selection_mmr_lambda": runtime.mmr_lambda,
            "evidence_compression_sentences": runtime.compression_sentences,
            "rewrite": rewrite_info,
        }
    dataset = dataset or {
        "name": "Kartivo",
        "dataset_sha": sha(KARTIVO / "dataset.yaml"),
        "kb_sha": sha(KARTIVO / "kb"),
    }
    return {
        "run": {
            "label": label,
            "started_at": started_at.isoformat(timespec="seconds"),
            "git_commit": os.environ.get("GIT_COMMIT", "unknown"),
            "git_dirty": os.environ.get("GIT_DIRTY", "unknown"),
            "dataset": dataset["name"],
            "dataset_sha": dataset["dataset_sha"],
            "kb_sha": dataset["kb_sha"],
            "only": ",".join(c.id for c in cases) if dataset.get("subset") else None,
        },
        "config": config,
        "index": index,
        "summary": summarise(rows),
        "by_tag": by_tag(rows),
        "cases": rows,
        "tokens_used": (rewrite_info or {}).get("total_tokens", 0),
    }


# ------------------------------------------------------------------ main


async def main(args: argparse.Namespace) -> int:
    try:
        cases = kartivo_cases()
    except DatasetProblems as exc:
        print(exc)
        return 2
    if args.only:
        cases = [c for c in cases if c.id in set(args.only.split(","))]
    previous = load_previous(args.compare) if args.compare else None
    base = Settings()
    techniques = {
        "retrieval_mode": args.mode or base.retrieval_mode,
        "evidence_budget_tokens": args.budget or base.evidence_budget_tokens,
        "mmr_lambda": base.selection_mmr_lambda if args.mmr is None else args.mmr,
        "compression_sentences": base.evidence_compression_sentences
        if args.compress is None
        else args.compress,
        "keyword_rescue_top_n": base.keyword_rescue_top_n
        if args.keyword_rescue is None
        else args.keyword_rescue,
        "rerank_enabled": not args.no_rerank,
        "rerank_candidates": args.rerank_n or base.rerank_candidates,
        "query_rewrite_enabled": args.query == "llm",
    }
    result = await evaluate_retrieval(
        cases,
        kartivo_files,
        label=args.label,
        techniques=techniques,
        query_mode=args.query,
        rerank_model=args.rerank,
        rerank_chars=args.rerank_chars,
        dataset={
            "name": "Kartivo",
            "dataset_sha": sha(KARTIVO / "dataset.yaml"),
            "kb_sha": sha(KARTIVO / "kb"),
            "subset": bool(args.only),
        },
    )
    result.pop("tokens_used", None)
    print_report(result)
    regressions = compare(result, previous) if previous else []
    if not args.no_save:
        RESULTS.mkdir(parents=True, exist_ok=True)
        started_at = datetime.fromisoformat(result["run"]["started_at"])
        name = (
            f"{started_at.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^a-z0-9-]+', '-', args.label.lower())}.json"
        )
        (RESULTS / name).write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"\nSaved docs/eval/results/{name}")
    if regressions and args.fail_on_regression:
        print(f"Regressions: {', '.join(regressions)}")
        return 1
    return 0


def cli() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--label", default="run", help="short name for this run, e.g. baseline or hybrid")
    parser.add_argument("--compare", help="'latest' or a results file to compare with")
    parser.add_argument(
        "--mode", choices=["vector", "hybrid"], help="retrieval mode (default: RETRIEVAL_MODE)"
    )
    parser.add_argument(
        "--rerank", help="cross-encoder model to try instead of RERANK_MODEL (from the cache volume)"
    )
    parser.add_argument(
        "--rerank-n", type=int, help="how many search results to rerank (default: RERANK_CANDIDATES)"
    )
    parser.add_argument("--no-rerank", action="store_true", help="measure without the reranker")
    parser.add_argument(
        "--rerank-chars", type=int, help="V6: characters of each passage the reranker reads (0 = all)"
    )
    parser.add_argument(
        "--query", choices=["v2", "standalone", "llm"], default="v2", help="how follow-ups are searched"
    )
    parser.add_argument("--mmr", type=float, help="MMR lambda for selection (1.0 = off)")
    parser.add_argument("--compress", type=int, help="keep N sentences per chunk (0 = off)")
    parser.add_argument(
        "--keyword-rescue", type=int, help="keyword top N passes the threshold (0 = off; needs hybrid)"
    )
    parser.add_argument(
        "--budget", type=int, help="evidence budget in tokens (default: EVIDENCE_BUDGET_TOKENS)"
    )
    parser.add_argument("--fail-on-regression", action="store_true")
    parser.add_argument("--only", help="comma-separated case ids (debugging)")
    parser.add_argument("--no-save", action="store_true", help="don't write a results file")
    sys.exit(asyncio.run(main(parser.parse_args())))


if __name__ == "__main__":
    cli()
