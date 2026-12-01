"""Evaluations from the admin panel (V3.5): start, watch, cancel, compare and export runs.

Runs are executed by the eval worker (app/evaluation/worker.py), never by the API process. Answer runs
use real LLM quota, so every start shows its estimated tokens, requests and time first (the admin
decides), and is audited.
"""

from __future__ import annotations

import math
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete, func, select, text

from app.admin import usage
from app.admin.audit import record
from app.admin.runtime import TECHNIQUE_FIELDS, RuntimeSettings, technique_config
from app.api.deps import AdminUser, AppSettings, DbSession, Runtime
from app.core.errors import AppError
from app.db.models import Document, EvalCase, EvalDataset, EvalRun, LlmCall, User
from app.evaluation.dataset import TAGS, load_subset
from app.retrieval.techniques import PRESETS

router = APIRouter(prefix="/evals")

ACTIVE = ("queued", "running", "cancelling")
MAX_ACTIVE = 5
# Measured on this stack (docs/eval/*.md): used only for the estimate shown before a run starts.
STARTUP_S = 35  # process start, models, migrations of the eval database
KARTIVO_INDEX_S = 25
LIVE_INDEX_S_PER_DOC = 1.5
SEARCH_S_PER_CASE = 0.05
RERANK_S_PER_CANDIDATE = 0.045
REWRITE_TOKENS = 180
ANSWER_CASE_TOKENS = 3400  # answer + judge, measured average (docs/eval/answers.md)
MEMORY_CASE_TOKENS = 900  # V5: about one extraction per scenario (app/evaluation/memory.py)
TOOL_CASE_TOKENS = 6000  # V4: ~2 model steps with the tool descriptions (app/evaluation/tools.py)
GROQ_REQUESTS_PER_DAY = 1000  # probed 2026-11-29 (docs/providers.md)
PACED_TOKENS_PER_MINUTE = 7000  # app/evaluation/answers.py TOKENS_PER_MINUTE
WORKER_APPLICATION_NAME = "eval-worker"  # app/evaluation/worker.py


def _harness():
    """The evaluation modules import the app factory, so they are loaded on first use (no import cycle)."""
    from app.evaluation import answers, run

    return run, answers


def _tools_harness():
    from app.evaluation import tools

    return tools


def _memory_harness():
    from app.evaluation import memory

    return memory


class EvalStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["retrieval", "answers", "tools", "memory"]
    label: str = Field(min_length=1, max_length=100)
    dataset_key: str = Field(default="kartivo", max_length=64)
    # Which technique settings to evaluate: the saved ones, an unsaved draft, a preset or another run's.
    settings_source: Literal["current", "draft", "preset", "run"] = "current"
    techniques: dict[str, Any] | None = None
    preset: str | None = None
    from_run: uuid.UUID | None = None
    case_ids: list[str] | None = Field(default=None, max_length=1000)
    tags: list[str] | None = None


def _summary_line(run: EvalRun) -> dict[str, Any]:
    s = run.summary or {}
    keys = {
        "retrieval": ("hit@5", "mrr", "sent_relevant", "sent_recall", "latency_ms_p50"),
        "memory": (
            "extraction_precision",
            "extraction_recall",
            "sensitive_storage_rate",
            "retrieval_hit_rate",
            "irrelevant_injection_rate",
        ),
        "tools": (
            "selection_accuracy",
            "argument_accuracy",
            "unnecessary_call_rate",
            "unsafe_call_rate",
            "tokens_avg",
        ),
    }.get(run.kind, ("faithfulness", "correctness", "abstention", "relevancy", "citation_correct"))
    return {k: s.get(k) for k in keys}


def _techniques_of(run: EvalRun) -> dict[str, Any]:
    t = (run.config or {}).get("techniques") or {}
    if (run.config or {}).get("imported"):  # older results files: map their config onto today's names
        t = {
            "retrieval_mode": t.get("retrieval_mode", "vector"),
            "rerank_enabled": bool(t.get("rerank_model")),
            "rerank_candidates": t.get("rerank_candidates"),
            "query_rewrite_enabled": t.get("query_mode") == "llm",
            "keyword_rescue_top_n": t.get("keyword_rescue_top_n", 0),
            "mmr_lambda": t.get("selection_mmr_lambda", 1.0),
            "compression_sentences": t.get("evidence_compression_sentences", 0),
            "evidence_budget_tokens": t.get("evidence_budget_tokens"),
            "retrieval_min_score": t.get("retrieval_min_score"),
            "retrieval_top_k": t.get("retrieval_top_k"),
        }
    return {k: v for k, v in t.items() if k in TECHNIQUE_FIELDS}


def _out(run: EvalRun, email: str | None, *, full: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": str(run.id),
        "kind": run.kind,
        "label": run.label,
        "status": run.status,
        "source": run.source,
        "dataset_key": run.dataset_key,
        "dataset_name": run.dataset_name,
        "techniques": _techniques_of(run),
        "case_count": len((run.config or {}).get("case_ids") or [])
        or len(((run.result or {}).get("cases")) or []),
        "progress": run.progress or {},
        "metrics": _summary_line(run),
        "estimate": run.estimate or {},
        "tokens_used": run.tokens_used,
        "error": run.error,
        "created_by": email,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "complete": bool(run.result and (run.result.get("run") or {}).get("complete", True)),
    }
    if full:
        result = run.result if run.result and "batches" not in run.result else None
        out["result"] = result
    return out


async def _run(db, run_id: uuid.UUID) -> EvalRun:
    run = await db.get(EvalRun, run_id)
    if run is None:
        raise AppError("not_found", "Evaluation not found.", status_code=404)
    return run


async def _emails(db, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return dict((await db.execute(select(User.id, User.email).where(User.id.in_(ids)))).all())


# ------------------------------------------------------------------ test sets and cases


async def _dataset(db, dataset_key: str) -> tuple[str, list[dict[str, Any]]]:
    """(name, cases as dicts) of a test set."""
    if dataset_key == "memory":  # V5: the built-in memory scenarios
        mem = _memory_harness()
        try:
            memory_cases = mem.load_cases()
        except mem.DatasetProblem as exc:
            raise AppError("dataset_invalid", str(exc), status_code=409) from None
        except OSError:
            raise AppError(
                "dataset_unavailable",
                "The memory test set isn't available to the server (docs/eval/memory is not mounted).",
                status_code=409,
            ) from None
        return "Memory (built-in)", [
            {
                "id": c.id,
                "question": " / ".join(c.messages)[:300],
                "answerable": True,
                "tags": sorted(c.tags),
                "history_turns": 0,
                "judge_subset": False,
            }
            for c in memory_cases
        ]
    if dataset_key == "tools":  # V4: the built-in tool-use set
        tools = _tools_harness()
        try:
            tool_cases = tools.load_cases()
        except tools.DatasetProblem as exc:
            raise AppError("dataset_invalid", str(exc), status_code=409) from None
        except OSError:
            raise AppError(
                "dataset_unavailable",
                "The tool test set isn't available to the server (docs/eval/tools is not mounted).",
                status_code=409,
            ) from None
        return "Tool use (built-in)", [
            {
                "id": c.id,
                "question": c.question,
                "answerable": True,
                "tags": sorted(c.tags),
                "history_turns": len(c.history),
                "judge_subset": False,
                "expect_tools": list(c.expect_tools),
            }
            for c in tool_cases
        ]
    if dataset_key == "kartivo":
        run_mod, _ = _harness()
        try:
            cases = run_mod.kartivo_cases()
        except run_mod.DatasetProblems as exc:
            raise AppError("dataset_invalid", str(exc), status_code=409) from None
        except OSError:
            raise AppError(
                "dataset_unavailable",
                "The Kartivo test set isn't available to the server (docs/eval/kartivo is not mounted).",
                status_code=409,
            ) from None
        subset = set(load_subset(run_mod.KARTIVO / "judge-subset.yaml"))
        return "Kartivo", [
            {
                "id": c.id,
                "question": c.question,
                "answerable": c.answerable,
                "tags": sorted(c.tags),
                "history_turns": len(c.history),
                "judge_subset": c.id in subset,
            }
            for c in cases
        ]
    try:
        dataset_id = uuid.UUID(dataset_key)
    except ValueError:
        raise AppError("not_found", "Test set not found.", status_code=404) from None
    dataset = await db.get(EvalDataset, dataset_id)
    if dataset is None:
        raise AppError("not_found", "Test set not found.", status_code=404)
    rows = await db.scalars(select(EvalCase).where(EvalCase.dataset_id == dataset_id).order_by(EvalCase.key))
    return dataset.name, [
        {
            "id": c.key,
            "question": c.question,
            "answerable": c.answerable,
            "tags": list(c.tags),
            "history_turns": len(c.history),
            "judge_subset": True,
        }
        for c in rows
    ]


@router.get("/cases")
async def list_cases(
    _: AdminUser, db: DbSession, dataset_key: Annotated[str, Query(max_length=64)] = "kartivo"
) -> dict[str, Any]:
    name, cases = await _dataset(db, dataset_key)
    tags = (
        sorted(_tools_harness().TAGS)
        if dataset_key == "tools"
        else sorted(_memory_harness().TAGS)
        if dataset_key == "memory"
        else sorted(TAGS)
    )
    return {"dataset_key": dataset_key, "name": name, "cases": cases, "tags": tags}


# ------------------------------------------------------------------ estimate and start


def _select_cases(body: EvalStart, cases: list[dict[str, Any]]) -> list[str]:
    known = {c["id"] for c in cases}
    if body.case_ids:
        unknown = [i for i in body.case_ids if i not in known]
        if unknown:
            raise AppError("invalid_cases", f"Unknown cases: {', '.join(unknown[:10])}", status_code=422)
        wanted = set(body.case_ids)
        chosen = [c["id"] for c in cases if c["id"] in wanted]
    elif body.kind == "answers":
        chosen = [c["id"] for c in cases if c["judge_subset"]]
    else:
        chosen = [c["id"] for c in cases]
    if body.tags:
        chosen = [c["id"] for c in cases if c["id"] in set(chosen) and set(c["tags"]) & set(body.tags)]
    if not chosen:
        raise AppError("invalid_cases", "No cases match this selection.", status_code=422)
    return chosen


async def _techniques(db, body: EvalStart, runtime: RuntimeSettings) -> dict[str, Any]:
    base = technique_config(runtime)
    if body.settings_source == "draft":
        values = {k: v for k, v in (body.techniques or {}).items() if k in TECHNIQUE_FIELDS}
    elif body.settings_source == "preset":
        if body.preset not in PRESETS:
            raise AppError("invalid_preset", "Unknown preset.", status_code=422)
        values = PRESETS[body.preset]
    elif body.settings_source == "run":
        if body.from_run is None:
            raise AppError("invalid_settings", "Choose the run whose settings to use.", status_code=422)
        values = {k: v for k, v in _techniques_of(await _run(db, body.from_run)).items() if v is not None}
    else:
        values = {}
    try:
        merged = RuntimeSettings.model_validate({**runtime.model_dump(), **values})
    except ValidationError as exc:
        raise AppError(
            "invalid_settings",
            "These settings are out of range.",
            status_code=422,
            details={
                "problems": [
                    {"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in exc.errors()
                ]
            },
        ) from None
    return {**base, **technique_config(merged)}


async def _estimate(
    db, body: EvalStart, techniques: dict[str, Any], case_ids: list[str], cases: list[dict[str, Any]]
) -> dict[str, Any]:
    n = len(case_ids)
    by_id = {c["id"]: c for c in cases}
    follow_ups = sum(1 for cid in case_ids if by_id[cid]["history_turns"])
    rewrite_calls = follow_ups if techniques.get("query_rewrite_enabled") else 0
    if body.dataset_key == "kartivo":
        index_s = KARTIVO_INDEX_S
    else:
        docs = await db.scalar(
            select(func.count())
            .select_from(Document)
            .where(
                Document.kind == "knowledge_base",
                Document.enabled.is_(True),
                Document.indexed_at.is_not(None),
            )
        )
        index_s = (docs or 0) * LIVE_INDEX_S_PER_DOC
    rerank_s = (
        RERANK_S_PER_CANDIDATE * techniques["rerank_candidates"] if techniques.get("rerank_enabled") else 0
    )
    if body.kind == "retrieval":
        tokens = rewrite_calls * REWRITE_TOKENS
        requests = rewrite_calls
        seconds = STARTUP_S + index_s + n * (SEARCH_S_PER_CASE + rerank_s) + rewrite_calls * 1.0
        batches = 1
    elif body.kind == "memory":
        tokens = n * MEMORY_CASE_TOKENS
        requests = n + sum(1 for cid in case_ids if "correction" in by_id[cid]["tags"])
        batches = math.ceil(n / _memory_harness().BATCH_SIZE)
        seconds = batches * STARTUP_S + max(tokens / PACED_TOKENS_PER_MINUTE * 60, n * 3.0)
    elif body.kind == "tools":
        tokens = n * TOOL_CASE_TOKENS + rewrite_calls * REWRITE_TOKENS
        requests = 2 * n + rewrite_calls
        batches = math.ceil(n / _tools_harness().BATCH_SIZE)
        paced_s = tokens / PACED_TOKENS_PER_MINUTE * 60
        seconds = batches * (STARTUP_S + KARTIVO_INDEX_S) + max(paced_s, n * 8.0)
    else:
        tokens = n * ANSWER_CASE_TOKENS + rewrite_calls * REWRITE_TOKENS
        requests = 2 * n + rewrite_calls
        batches = math.ceil(n / 5)
        paced_s = tokens / PACED_TOKENS_PER_MINUTE * 60
        seconds = batches * (STARTUP_S + index_s) + max(paced_s, n * 8.0)
    window = usage.day_window("UTC")
    requests_today = await db.scalar(
        select(func.count()).select_from(LlmCall).where(LlmCall.created_at >= window.start)
    )
    return {
        "cases": n,
        "batches": batches,
        "llm_tokens": tokens,
        "llm_requests": requests,
        "seconds": round(seconds),
        "uses_llm": tokens > 0,
        "requests_per_day_limit": GROQ_REQUESTS_PER_DAY,
        "requests_today": int(requests_today or 0),
        "share_of_daily_requests": round(requests / GROQ_REQUESTS_PER_DAY, 3),
        "tokens_per_minute_limit": 8000,
        "note": (
            "No LLM calls: costs no quota."
            if tokens == 0
            else "Uses real LLM quota. Paced under 7,000 tokens per minute; a rate limit stops the run "
            "and keeps the results so far."
        ),
    }


async def _prepare(db, body: EvalStart, runtime: RuntimeSettings) -> tuple[str, list[str], dict, dict]:
    # Tool and memory runs always use their built-in set, and those sets only make sense for their kind.
    if body.kind in ("tools", "memory"):
        body.dataset_key = body.kind
    elif body.dataset_key in ("tools", "memory"):
        raise AppError("invalid_cases", "That test set is only for its own kind of run.", status_code=422)
    name, cases = await _dataset(db, body.dataset_key)
    case_ids = _select_cases(body, cases)
    techniques = await _techniques(db, body, runtime)
    estimate = await _estimate(db, body, techniques, case_ids, cases)
    return name, case_ids, techniques, estimate


@router.post("/estimate")
async def estimate(body: EvalStart, _: AdminUser, db: DbSession, runtime: Runtime) -> dict[str, Any]:
    _, case_ids, techniques, est = await _prepare(db, body, runtime)
    return {"estimate": est, "techniques": techniques, "case_ids": case_ids}


@router.post("", status_code=status.HTTP_201_CREATED)
async def start(
    body: EvalStart, admin: AdminUser, db: DbSession, runtime: Runtime, settings: AppSettings
) -> dict[str, Any]:
    active = await db.scalar(select(func.count()).select_from(EvalRun).where(EvalRun.status.in_(ACTIVE)))
    if (active or 0) >= MAX_ACTIVE:
        raise AppError(
            "too_many_evaluations",
            f"{MAX_ACTIVE} evaluations are already queued or running. Wait for one to finish.",
            status_code=409,
        )
    name, case_ids, techniques, est = await _prepare(db, body, runtime)
    if body.dataset_key not in ("kartivo", "tools", "memory"):
        from app.evaluation.live import dataset_problems

        if problems := await dataset_problems(db, uuid.UUID(body.dataset_key)):
            raise AppError(
                "dataset_invalid",
                "Fix this test set's problems before running it (see the test set page).",
                status_code=409,
                details={"problems": problems[:20]},
            )
    if body.kind != "retrieval" and settings.provider == "groq" and not settings.groq_api_key:
        raise AppError(
            "provider_not_configured", "Answer and tool-use runs need GROQ_API_KEY in .env.", status_code=409
        )
    run = EvalRun(
        kind=body.kind,
        label=body.label.strip(),
        status="queued",
        source="admin",
        dataset_key=body.dataset_key,
        dataset_name=name,
        config={
            "techniques": techniques,
            "case_ids": case_ids,
            "settings_source": body.settings_source,
            "preset": body.preset,
            "from_run": str(body.from_run) if body.from_run else None,
            "tags": body.tags,
        },
        progress={"phase": "queued"},
        estimate=est,
        created_by=admin.id,
    )
    db.add(run)
    await db.flush()
    await record(
        db,
        "eval.start",
        admin.id,
        "eval_run",
        run.id,
        {"kind": body.kind, "label": run.label, "cases": len(case_ids), "llm_tokens": est["llm_tokens"]},
    )
    await db.commit()
    await db.refresh(run)
    return _out(run, admin.email)


# ------------------------------------------------------------------ list, detail, cancel, delete


@router.get("/worker")
async def worker_status(_: AdminUser, db: DbSession) -> dict[str, Any]:
    alive = (
        await db.scalar(
            # Only a worker on THIS database: another stack's worker on the same server doesn't count.
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE application_name = :n AND datname = current_database()"
            ).bindparams(n=WORKER_APPLICATION_NAME)
        )
        or 0
    ) > 0
    counts = dict(
        (
            await db.execute(
                select(EvalRun.status, func.count())
                .where(EvalRun.status.in_(ACTIVE))
                .group_by(EvalRun.status)
            )
        ).all()
    )
    return {"alive": alive, "queued": counts.get("queued", 0), "running": counts.get("running", 0)}


@router.get("")
async def list_runs(
    _: AdminUser,
    db: DbSession,
    kind: Annotated[Literal["retrieval", "answers", "tools", "memory"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, Any]:
    stmt = select(EvalRun).order_by(EvalRun.created_at.desc()).limit(limit)
    if kind:
        stmt = stmt.where(EvalRun.kind == kind)
    runs = list(await db.scalars(stmt))
    emails = await _emails(db, {r.created_by for r in runs})
    return {"items": [_out(r, emails.get(r.created_by)) for r in runs]}


def _restrict(
    result: dict[str, Any], ids: set[str], kind: str, run_mod: Any, answers_mod: Any
) -> dict[str, Any]:
    rows = [r for r in result["cases"] if r["id"] in ids]
    if kind == "retrieval":
        return {**result, "cases": rows, "summary": run_mod.summarise(rows), "by_tag": run_mod.by_tag(rows)}
    if kind in ("tools", "memory"):
        mod = _tools_harness() if kind == "tools" else _memory_harness()
        return {**result, "cases": rows, "summary": mod.summarise(rows), "by_tag": mod.by_tag(rows)}
    return {**result, "cases": rows, "summary": answers_mod.summarise(rows)}


@router.get("/compare")
async def compare_runs(
    _: AdminUser, db: DbSession, a: Annotated[uuid.UUID, Query()], b: Annotated[uuid.UUID, Query()]
) -> dict[str, Any]:
    """`a` is the baseline, `b` the new run."""
    run_mod, answers_mod = _harness()
    old, new = await _run(db, a), await _run(db, b)
    if old.kind != new.kind:
        raise AppError("not_comparable", "Compare runs of the same kind.", status_code=422)
    if not (old.result and new.result and "cases" in old.result and "cases" in new.result):
        raise AppError("not_comparable", "Both runs must have finished.", status_code=422)
    ta, tb = _techniques_of(old), _techniques_of(new)
    config_diff = [
        {"setting": k, "a": ta.get(k), "b": tb.get(k)}
        for k in TECHNIQUE_FIELDS
        if ta.get(k) != tb.get(k) and not (ta.get(k) is None or tb.get(k) is None)
    ]
    ids_a, ids_b = {r["id"] for r in old.result["cases"]}, {r["id"] for r in new.result["cases"]}
    same_cases = ids_a == ids_b
    common = ids_a & ids_b
    if not common:
        raise AppError("not_comparable", "These runs have no questions in common.", status_code=422)
    old_result, new_result = old.result, new.result
    if not same_cases:  # compare like with like: both runs' numbers recomputed on the shared questions
        old_result = _restrict(old_result, common, new.kind, run_mod, answers_mod)
        new_result = _restrict(new_result, common, new.kind, run_mod, answers_mod)
    out: dict[str, Any] = {
        "a": _out(old, None),
        "b": _out(new, None),
        "config_diff": config_diff,
        "same_cases": same_cases,
        "compared_cases": len(common),
        "same_dataset": old.result["run"].get("dataset_sha") == new.result["run"].get("dataset_sha"),
        "same_kb": old.result["run"].get("kb_sha") == new.result["run"].get("kb_sha"),
    }
    if new.kind == "retrieval":
        out |= run_mod.compare_results(new_result, old_result)
        by_tag_old, by_tag_new = old_result.get("by_tag") or {}, new_result.get("by_tag") or {}
        out["by_tag"] = [
            {
                "tag": t,
                "n": by_tag_new[t]["n"],
                "a": by_tag_old.get(t, {}).get("hit@5"),
                "b": by_tag_new[t]["hit@5"],
            }
            for t in sorted(by_tag_new)
        ]
    elif new.kind == "memory":
        out["metrics"] = _memory_harness().compare_memory(new_result, old_result)
        out["regressions"] = [m["metric"] for m in out["metrics"] if m["regression"]]
        out["worse_cases"] = []
    elif new.kind == "tools":
        tools = _tools_harness()
        out["metrics"] = tools.compare_tools(new_result, old_result)
        out["regressions"] = [m["metric"] for m in out["metrics"] if m["regression"]]
        old_rows = {r["id"]: r for r in old_result["cases"]}
        out["worse_cases"] = [
            {"id": r["id"], "metric": "selection_accuracy", "a": 1.0, "b": 0.0}
            for r in new_result["cases"]
            if (old_rows.get(r["id"]) or {}).get("selection_correct") and r.get("selection_correct") is False
        ]
    else:
        out["metrics"] = answers_mod.compare_answers(new_result, old_result)
        out["regressions"] = [m["metric"] for m in out["metrics"] if m["regression"]]
        old_rows = {r["id"]: r for r in old_result["cases"]}
        changed = []
        for r in new_result["cases"]:
            o = old_rows.get(r["id"])
            if not o or not (o.get("judge") and r.get("judge")):
                continue
            for k in ("faithfulness", "correctness"):
                if (o["judge"].get(k) or 0) - (r["judge"].get(k) or 0) > 0.2:
                    changed.append({"id": r["id"], "metric": k, "a": o["judge"][k], "b": r["judge"][k]})
        out["worse_cases"] = changed
    return out


@router.get("/{run_id}")
async def get_run(run_id: uuid.UUID, _: AdminUser, db: DbSession) -> dict[str, Any]:
    run = await _run(db, run_id)
    emails = await _emails(db, {run.created_by})
    return _out(run, emails.get(run.created_by), full=True)


@router.get("/{run_id}/export")
async def export_run(run_id: uuid.UUID, _: AdminUser, db: DbSession) -> Response:
    run = await _run(db, run_id)
    if not run.result:
        raise AppError("not_finished", "This evaluation has no results yet.", status_code=409)
    stamp = (run.started_at or run.created_at or datetime.now()).strftime("%Y%m%d-%H%M%S")
    slug = "".join(ch if ch.isalnum() else "-" for ch in run.label.lower()).strip("-") or "run"
    prefix = "" if run.kind == "retrieval" else f"{run.kind}-"
    name = f"{stamp}-{prefix}{slug}.json"
    return JSONResponse(run.result, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/{run_id}/cancel")
async def cancel_run(run_id: uuid.UUID, admin: AdminUser, db: DbSession) -> dict[str, Any]:
    run = await _run(db, run_id)
    if run.status == "queued":
        run.status, run.finished_at = "cancelled", func.now()
    elif run.status == "running":
        run.status = "cancelling"  # the worker stops the process
    else:
        raise AppError(
            "not_cancellable", "Only queued or running evaluations can be cancelled.", status_code=409
        )
    await record(db, "eval.cancel", admin.id, "eval_run", run.id, {"label": run.label})
    await db.commit()
    await db.refresh(run)
    return _out(run, admin.email)


@router.delete("/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_run(run_id: uuid.UUID, admin: AdminUser, db: DbSession) -> Response:
    run = await _run(db, run_id)
    if run.status in ACTIVE:
        raise AppError("eval_active", "Cancel the evaluation before deleting it.", status_code=409)
    await db.execute(delete(EvalRun).where(EvalRun.id == run_id))
    await record(db, "eval.delete", admin.id, "eval_run", run_id, {"label": run.label})
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
