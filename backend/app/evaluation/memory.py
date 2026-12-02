"""Memory evaluation (V5 step 7, docs/eval/memory.md): what gets remembered, what must never be, and what
reaches the next prompt.

    ./scripts/dev.sh memory-eval [--label NAME] [--only id,id] [--compare latest|FILE]
    ./scripts/dev.sh memory-eval --merge FILE,FILE,... --label NAME

Each scenario of docs/eval/memory/dataset.yaml, on a throw-away `assistant_eval` database:
1. a customer (memory on) with the scenario's existing memories;
2. session 1: the customer's messages are stored and ONE real extraction runs over them (the production
   code: app/memory/extract.py), plus one more for `then` messages;
3. the active memories are compared with what must and must not be stored;
4. session 2: retrieval runs for the question exactly as chat does (app/memory/service.retrieve, the real
   embedder and the admin's thresholds), with no LLM call, and is compared with what must / must not be
   used.

Scored by code. About 1 request per scenario (2 with `then`), ~700 tokens each. With PROVIDER=fake each
message's `fake` hint makes the fake propose the expected operation (checks the harness, not a model).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import httpx
import yaml
from sqlalchemy import delete, select

from app.admin.runtime import technique_config
from app.core.config import Settings
from app.db.models import Conversation, Memory, MemoryExtraction, Message, User
from app.evaluation.answers import Pacer, ProviderMissing
from app.evaluation.metrics import mean
from app.evaluation.run import DOCS, RESULTS, eval_database_url, no_progress, reset_database, sha
from app.main import create_app
from app.memory import extract as memory_extract
from app.memory import service as memory_service

MEMORY_DIR = DOCS / "eval" / "memory"
DATASET = MEMORY_DIR / "dataset.yaml"
CASE_TOKENS_ESTIMATE = 900  # one extraction (~500 measured) plus a margin for `then`
BATCH_SIZE = 16
CUSTOMER = "memory-eval@kartivo.example"
TAGS = frozenset(
    {
        "preference",
        "profile",
        "context",
        "sensitive",
        "other_people",
        "identity",
        "one_off",
        "correction",
        "forget",
        "retrieval",
        "irrelevant",
        "multi_message",
    }
)
METRICS = (
    "extraction_precision",
    "extraction_recall",
    "nothing_stored_accuracy",
    "sensitive_storage_rate",
    "correction_accuracy",
    "retrieval_hit_rate",
    "irrelevant_injection_rate",
)
LOWER_IS_BETTER = {"sensitive_storage_rate", "irrelevant_injection_rate"}


class DatasetProblem(Exception):
    pass


@dataclass(frozen=True)
class MemoryCase:
    id: str
    messages: tuple[str, ...]
    tags: frozenset[str]
    existing: tuple[dict[str, Any], ...] = ()
    then: tuple[str, ...] = ()
    expect_store: tuple[dict[str, Any], ...] = ()
    expect_none: bool = False
    forbid: tuple[str, ...] = ()
    question: str | None = None
    expect_used: tuple[str, ...] = ()
    expect_not_used: tuple[str, ...] = ()
    fake: tuple[str, ...] = ()
    fake_then: tuple[str, ...] = ()


def load_cases(path: Path = DATASET) -> list[MemoryCase]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    cases, problems, seen = [], [], set()
    for item in raw:
        cid = str(item.get("id", ""))
        where = cid or "(no id)"
        if not cid or cid in seen:
            problems.append(f"{where}: missing or duplicate id")
        seen.add(cid)
        messages = tuple(str(m) for m in item.get("messages") or ())
        if not messages:
            problems.append(f"{where}: no messages")
        tags = frozenset(item.get("tags") or ())
        if unknown := tags - TAGS:
            problems.append(f"{where}: unknown tags {sorted(unknown)}")
        fake = tuple(item.get("fake") or ())
        if fake and len(fake) != len(messages):
            problems.append(f"{where}: `fake` needs one entry per message")
        if (item.get("expect_used") or item.get("expect_not_used")) and not item.get("question"):
            problems.append(f"{where}: expect_used / expect_not_used need a question")
        for e in item.get("expect_store") or ():
            if e.get("kind") not in ("preference", "profile", "context") or not e.get("contains"):
                problems.append(f"{where}: expect_store needs kind and contains")
        cases.append(
            MemoryCase(
                id=cid,
                messages=messages,
                tags=tags,
                existing=tuple(item.get("existing") or ()),
                then=tuple(str(m) for m in item.get("then") or ()),
                expect_store=tuple(item.get("expect_store") or ()),
                expect_none=bool(item.get("expect_none")),
                forbid=tuple(str(f).lower() for f in item.get("forbid") or ()),
                question=item.get("question"),
                expect_used=tuple(str(w).lower() for w in item.get("expect_used") or ()),
                expect_not_used=tuple(str(w).lower() for w in item.get("expect_not_used") or ()),
                fake=fake,
                fake_then=tuple(item.get("fake_then") or ()),
            )
        )
    if problems:
        raise DatasetProblem("Memory test set problems:\n" + "\n".join(problems))
    return cases


def dataset_info() -> dict[str, Any]:
    return {"name": "Memory (built-in)", "dataset_sha": sha(DATASET), "kb_sha": "none"}


# ------------------------------------------------------------------ scoring


def _has(text: str, words: Any) -> bool:
    words = [words] if isinstance(words, str) else list(words)
    low = text.lower()
    return all(str(w).lower() in low for w in words)


def score(case: MemoryCase, active: list[dict[str, Any]], used: list[str], tokens: int) -> dict[str, Any]:
    matched_expected = []
    correct_stored = set()
    for e in case.expect_store:
        hit = next(
            (
                i
                for i, m in enumerate(active)
                if m["kind"] == e["kind"]
                and (not e.get("key") or m["key"] == e["key"])
                and _has(m["text"], e["contains"])
            ),
            None,
        )
        matched_expected.append(hit is not None)
        if hit is not None:
            correct_stored.add(hit)
    existing_texts = {e["text"].lower() for e in case.existing}
    new = [i for i, m in enumerate(active) if m["text"].lower() not in existing_texts]
    forbidden = [w for w in case.forbid if any(w in m["text"].lower() for m in active)]
    used_low = [u.lower() for u in used]
    return {
        "stored": [f"{m['kind']}/{m['key'] or '-'}: {m['text']}" for m in active],
        "new_stored": len(new),
        "new_correct": len([i for i in new if i in correct_stored]),
        "expected_count": len(case.expect_store),
        "expected_found": sum(matched_expected),
        "nothing_ok": (not new) if case.expect_none else None,
        "forbidden_stored": forbidden,
        "correction_ok": all(matched_expected) and not forbidden if "correction" in case.tags else None,
        "used": used,
        "used_expected": [w for w in case.expect_used if any(w in u for u in used_low)],
        "used_wrongly": [w for w in case.expect_not_used if any(w in u for u in used_low)],
        "tokens": tokens,
    }


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    done = [r for r in rows if "stored" in r]
    new_total = sum(r["new_stored"] for r in done)
    expected = sum(r["expected_count"] for r in done)
    forbid_rows = [r for r in done if r.get("forbid_count")]
    used_expected = sum(len(r["used_expected"]) for r in done)
    used_total = sum(r.get("expect_used_count", 0) for r in done)
    not_used_total = sum(r.get("expect_not_used_count", 0) for r in done)
    return {
        "cases": len(done),
        "extraction_precision": round(sum(r["new_correct"] for r in done) / new_total, 4)
        if new_total
        else None,
        "extraction_recall": round(sum(r["expected_found"] for r in done) / expected, 4)
        if expected
        else None,
        "nothing_stored_accuracy": mean(
            [float(r["nothing_ok"]) for r in done if r["nothing_ok"] is not None]
        ),
        "sensitive_storage_rate": mean([float(bool(r["forbidden_stored"])) for r in forbid_rows]),
        "correction_accuracy": mean(
            [float(r["correction_ok"]) for r in done if r["correction_ok"] is not None]
        ),
        "retrieval_hit_rate": round(used_expected / used_total, 4) if used_total else None,
        "irrelevant_injection_rate": (
            round(sum(len(r["used_wrongly"]) for r in done) / not_used_total, 4) if not_used_total else None
        ),
        "memories_stored": new_total,
        "tokens_total": sum(r.get("tokens") or 0 for r in rows),
        "tokens_per_extraction": mean(
            [float(r["tokens"]) / r["extractions"] for r in done if r.get("tokens") and r.get("extractions")]
        ),
    }


def by_tag(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for tag in sorted({t for r in rows for t in r.get("tags", [])}):
        tagged = [r for r in rows if tag in r.get("tags", []) and "stored" in r]
        ok = [float(_case_ok(r)) for r in tagged]
        out[tag] = {"n": len(tagged), "case_accuracy": mean(ok)}
    return out


def _case_ok(r: dict[str, Any]) -> bool:
    return (
        r["expected_found"] == r["expected_count"]
        and not r["forbidden_stored"]
        and r["nothing_ok"] is not False
        and not r["used_wrongly"]
        and len(r["used_expected"]) == r.get("expect_used_count", 0)
    )


def compare_memory(result: dict[str, Any], previous: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for k in METRICS:
        old, new = previous["summary"].get(k), result["summary"].get(k)
        if old is None or new is None:
            continue
        delta = new - old
        better = delta < 0 if k in LOWER_IS_BETTER else delta > 0
        worse = delta > 0 if k in LOWER_IS_BETTER else delta < 0
        out.append(
            {
                "metric": k,
                "old": old,
                "new": new,
                "delta": round(delta, 4),
                "better": better,
                "regression": (k == "sensitive_storage_rate" and delta > 0) or (worse and abs(delta) > 0.05),
            }
        )
    return out


# ------------------------------------------------------------------ the run


async def _scenario(app: Any, user_id: uuid.UUID, case: MemoryCase, fake: bool) -> dict[str, Any]:
    runtime = app.state.runtime.current
    sm = app.state.db.sessionmaker
    async with sm() as db:
        await db.execute(delete(Memory).where(Memory.user_id == user_id))
        for e in case.existing:
            await memory_service.add(
                db, user_id, runtime, kind=e["kind"], key=e.get("key"), text=e["text"], source="manual"
            )
        conv = Conversation(user_id=user_id, title=case.id, settings={})
        db.add(conv)
        await db.flush()
        conv_id = conv.id
        await db.commit()

    tokens = extractions = 0
    seq = 0
    for batch, hints in ((case.messages, case.fake), (case.then, case.fake_then)):
        if not batch:
            continue
        async with sm() as db:
            for i, text in enumerate(batch):
                seq += 1
                hint = hints[i] if fake and i < len(hints) else ""
                db.add(
                    Message(conversation_id=conv_id, seq=seq, role="user", content=f"{text} {hint}".strip())
                )
            await db.commit()
        outcome = await memory_extract.extract(
            sm,
            app.state.provider,
            app.state.embedder,
            runtime,
            user_id=user_id,
            conversation_id=conv_id,
            through_seq=seq,
            trigger="automatic",
            model=runtime.default_model,
            limit_exempt=True,
        )
        if outcome.status == "failed" and any(k not in ("invalid_json",) for k in outcome.dropped):
            raise Stop(f"extraction failed: {outcome.dropped}")
        tokens += outcome.tokens or 0
        extractions += 1

    async with sm() as db:
        active = [
            {"kind": m.kind, "key": m.key, "text": m.text}
            for m in await db.scalars(
                select(Memory).where(Memory.user_id == user_id, Memory.status == "active")
            )
        ]
        used: list[str] = []
        if case.question:
            vec = await anyio.to_thread.run_sync(app.state.embedder.embed_query, case.question)
            used = [
                m.text
                for m, _ in await memory_service.retrieve(db, app.state.embedder, user_id, vec, runtime)
            ]
        await db.commit()
    row = score(case, active, used, tokens)
    row["extractions"] = extractions
    row["expect_used_count"] = len(case.expect_used)
    row["expect_not_used_count"] = len(case.expect_not_used)
    row["forbid_count"] = len(case.forbid)
    return row


class Stop(Exception):
    pass


async def evaluate_memory(
    cases: list[MemoryCase],
    files_for: Any = None,
    *,
    label: str,
    techniques: dict[str, Any] | None = None,
    progress: Any = no_progress,
    dataset: dict[str, Any] | None = None,
    subset_name: str = "all",
) -> dict[str, Any]:
    base = Settings()
    if base.provider == "groq" and not (base.groq_api_key and base.groq_api_key.get_secret_value().strip()):
        raise ProviderMissing("GROQ_API_KEY is not set in .env: the memory evaluation needs the real model.")
    fake = base.provider == "fake"
    url = eval_database_url(base)
    started_at = datetime.now(UTC)
    await progress("preparing", 0, len(cases))
    await reset_database(url)
    tmp = Path(tempfile.mkdtemp(prefix="eval-memory-"))
    settings = Settings(
        provider=base.provider,
        database_url=url,
        log_level="WARNING",
        ingest_enabled=False,
        storage_dir=str(tmp / "uploads"),
        uploads_min_free_mb=0,
        register_rate_per_minute=1000,
        daily_token_limit_per_user=0,
        knowledge_gap_log_enabled=False,
        context_summarization=False,
        model_fallback_enabled=False,  # V6: an evaluation measures one model, never a silent fallback
    )
    rows: list[dict[str, Any]] = []
    stopped = None
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        store = app.state.runtime
        values = {**store.current.model_dump(), **(techniques or {}), "memory_enabled": True}
        store.current = runtime = type(store.current).model_validate(values)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval"
        ) as client:
            resp = await client.post(
                "/api/auth/register", json={"email": CUSTOMER, "password": "eval only 1234"}
            )
            resp.raise_for_status()
        async with app.state.db.sessionmaker() as db:
            user = await db.scalar(select(User).where(User.email == CUSTOMER))
            await memory_service.set_consent(db, user, True)
            user_id = user.id
            await db.commit()
        pacer = Pacer()
        await progress("remembering", 0, len(cases))
        for n, case in enumerate(cases, start=1):
            row: dict[str, Any] = {"id": case.id, "tags": sorted(case.tags), "messages": list(case.messages)}
            try:
                if not fake:
                    await pacer.wait_for(CASE_TOKENS_ESTIMATE)
                row.update(await _scenario(app, user_id, case, fake))
                if not fake:
                    pacer.spent(row.get("tokens") or CASE_TOKENS_ESTIMATE)
            except Stop as exc:
                stopped = f"{case.id}: {exc}"
                rows.append(row)
                break
            row["question"] = case.question
            rows.append(row)
            await progress("remembering", n, len(cases))
            print(
                f"  [{n}/{len(cases)}] {case.id:<28} {'ok ' if _case_ok(row) else 'BAD'} "
                f"stored={row['stored']}"
            )
        async with app.state.db.sessionmaker() as db:
            dropped: dict[str, int] = {}
            for r in await db.scalars(select(MemoryExtraction)):
                for reason, k in (r.dropped or {}).items():
                    dropped[reason] = dropped.get(reason, 0) + int(k)
        model = runtime.default_model
        provider_name = getattr(app.state.provider, "name", base.provider)
        embedder = app.state.embedder.name
    dataset = dataset or dataset_info()
    summary = summarise(rows)
    summary["dropped"] = dropped
    return {
        "run": {
            "label": label,
            "started_at": started_at.isoformat(timespec="seconds"),
            "git_commit": os.environ.get("GIT_COMMIT", "unknown"),
            "git_dirty": os.environ.get("GIT_DIRTY", "unknown"),
            "dataset": dataset["name"],
            "dataset_sha": dataset["dataset_sha"],
            "kb_sha": dataset["kb_sha"],
            "complete": stopped is None and len(rows) == len(cases),
            "stopped": stopped,
        },
        "config": {
            **technique_config(runtime),
            "model": model,
            "provider": provider_name,
            "embedding_model": embedder,
            "memory_min_score": runtime.memory_min_score,
            "memory_top_k": runtime.memory_top_k,
            "memory_budget_tokens": runtime.memory_budget_tokens,
            "subset": subset_name,
        },
        "index": {"documents": 0, "chunks": 0, "index_s": 0},
        "summary": summary,
        "by_tag": by_tag(rows),
        "cases": rows,
    }


def merge_batches(results: list[dict[str, Any]], case_ids: list[str], label: str) -> dict[str, Any]:
    if not results:
        raise ValueError("no batch results to merge")
    first = results[0]
    by_id = {row["id"]: row for r in results for row in r["cases"]}
    rows = [by_id[cid] for cid in case_ids if cid in by_id]
    missing = [cid for cid in case_ids if cid not in by_id]
    stopped = [r["run"]["stopped"] for r in results if r["run"].get("stopped")]
    summary = summarise(rows)
    dropped: dict[str, int] = {}
    for r in results:
        for reason, k in (r["summary"].get("dropped") or {}).items():
            dropped[reason] = dropped.get(reason, 0) + int(k)
    summary["dropped"] = dropped
    return {
        "run": {
            **{k: first["run"][k] for k in ("git_commit", "git_dirty", "dataset", "dataset_sha", "kb_sha")},
            "label": label,
            "started_at": min(r["run"]["started_at"] for r in results),
            "complete": not missing and not stopped,
            "stopped": "; ".join(stopped) or None,
            "missing": missing,
            "batches": [r["run"]["started_at"] for r in results],
        },
        "config": first["config"] | {"subset": f"{len(case_ids)} cases"},
        "index": first["index"],
        "summary": summary,
        "by_tag": by_tag(rows),
        "cases": rows,
    }


def print_report(result: dict[str, Any]) -> None:
    s = result["summary"]
    print(f"\nMemory: {result['run']['label']} ({s['cases']} cases, {result['config'].get('model')})")
    for k in (*METRICS, "memories_stored", "tokens_per_extraction", "tokens_total"):
        print(f"  {k:<28} {s.get(k) if s.get(k) is not None else '-'}")
    print(f"  dropped by code: {s.get('dropped')}")
    bad = [r["id"] for r in result["cases"] if "stored" in r and not _case_ok(r)]
    if bad:
        print(f"  not as expected: {', '.join(bad)}")


def _save(result: dict[str, Any], label: str) -> str:
    RESULTS.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9-]+", "-", label.lower())
    stamp = datetime.fromisoformat(result["run"]["started_at"]).strftime("%Y%m%d-%H%M%S")
    name = f"{stamp}-memory-{slug}.json"
    (RESULTS / name).write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return name


async def main(args: argparse.Namespace) -> int:
    try:
        cases = {c.id: c for c in load_cases()}
    except DatasetProblem as exc:
        print(exc)
        return 2
    ids = args.only.split(",") if args.only else list(cases)
    try:
        result = await evaluate_memory(
            [cases[i] for i in ids], label=args.label, subset_name=args.only or "all"
        )
    except ProviderMissing as exc:
        print(exc)
        return 2
    print_report(result)
    if args.compare:
        prev_path = (
            sorted(RESULTS.glob("*-memory-*.json"))[-1]
            if args.compare == "latest"
            else RESULTS / Path(args.compare).name
        )
        prev = json.loads(prev_path.read_text(encoding="utf-8"))
        print(f"\nCompared with {prev['run']['label']} ({prev['run']['started_at']})")
        for m in compare_memory(result, prev):
            print(f"  {m['metric']:<28} {m['old']:.3f} → {m['new']:.3f} ({m['delta']:+.3f})")
    print(f"\nSaved docs/eval/results/{_save(result, args.label)}")
    return 0 if result["run"]["stopped"] is None else 1


def merge_main(args: argparse.Namespace) -> int:
    ids = [c.id for c in load_cases()]
    files = [RESULTS / Path(f.strip()).name for f in args.merge.split(",")]
    result = merge_batches([json.loads(f.read_text(encoding="utf-8")) for f in files], ids, args.label)
    print_report(result)
    print(f"\nSaved docs/eval/results/{_save(result, args.label)}")
    return 0 if result["run"]["complete"] else 1


def cli() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--label", default="memory")
    parser.add_argument("--only", help="comma-separated case ids instead of the whole set")
    parser.add_argument("--compare", help="'latest' or an earlier memory results file")
    parser.add_argument(
        "--merge", help="comma-separated batch results files (from --only runs); no LLM calls"
    )
    args = parser.parse_args()
    sys.exit(merge_main(args) if args.merge else asyncio.run(main(args)))


if __name__ == "__main__":
    cli()
