"""Run one evaluation queued from the admin panel (V3.5). Started by the eval worker, one process per job
(or per batch of answer cases), so the memory of the second embedder, reranker and app is released after
every run (docs/eval/answers.md: why batches):

    python -m app.evaluation.jobs <run_id> [--batch N]

The test set is either the built-in Kartivo set or an admin-made set (eval_datasets). Admin sets are run
against a COPY of the live knowledge base: the enabled, indexed documents' original files are uploaded into
the throw-away `assistant_eval` database, so the live data is only read, never changed.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.admin.ids import DEFAULT_ORG_ID
from app.admin.runtime import RuntimeSettingsStore
from app.core.config import Settings
from app.db.models import Document, EvalDataset, EvalRun, LlmCall
from app.documents.storage import Storage
from app.evaluation import answers as answers_mod
from app.evaluation import memory as memory_mod
from app.evaluation import run as run_mod
from app.evaluation import tools as tools_mod
from app.evaluation.dataset import Case, load_subset, validate_against
from app.evaluation.live import dataset_cases, live_documents_filter, live_sources

BATCH_SIZE = 5  # answer cases per process (memory; docs/eval/answers.md)
PROGRESS_EVERY_S = 1.0
# The live assistant's own text goes with an admin set's answer run, so answers read like production.
ASSISTANT_FIELDS = ("business_name", "instructions", "support_contact", "general_answers_enabled")


class Cancelled(Exception):
    pass


class JobFailed(Exception):
    pass


# ------------------------------------------------------------------ test sets


def kartivo_case_ids(kind: str) -> list[str]:
    """Default cases: all 122 for retrieval, the 25-case judge subset for answers."""
    if kind == "answers":
        return load_subset(run_mod.KARTIVO / "judge-subset.yaml")
    if kind == "tools":
        return [c.id for c in tools_mod.load_cases()]
    if kind == "memory":
        return [c.id for c in memory_mod.load_cases()]
    return [c.id for c in run_mod.kartivo_cases()]


def _sha(value: Any) -> str:
    return hashlib.sha1(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:12]


async def live_kb_files(db: AsyncSession, settings: Settings) -> tuple[Any, str, int]:
    """A function giving copies of the live knowledge-base files (for `index_kb`), the KB hash, and count."""
    docs = list(await db.scalars(select(Document).where(*live_documents_filter()).order_by(Document.title)))
    storage = Storage(settings.storage_dir)
    sources = [(d.filename, storage.path(d.storage_key), d.title) for d in docs]
    kb_sha = _sha([(d.title, d.sha256.hex() if d.sha256 else None) for d in docs])

    def files_for(tmp: Path) -> list[run_mod.KbFile]:
        out = []
        target = tmp / "live-kb"
        target.mkdir(parents=True, exist_ok=True)
        for i, (filename, path, title) in enumerate(sources):
            if not path.is_file():
                raise JobFailed(f"The stored file for {title!r} is missing; re-upload it.")
            copy = target / f"{i:04d}-{filename}"
            shutil.copyfile(path, copy)
            out.append(run_mod.KbFile(filename, copy, title))
        return out

    return files_for, kb_sha, len(docs)


async def load_dataset(
    sessionmaker: async_sessionmaker[AsyncSession], run: EvalRun, settings: Settings
) -> tuple[list[Case], Any, dict[str, Any], dict[str, Any]]:
    """(cases, files_for, dataset info, extra runtime settings) for this run."""
    if run.dataset_key == "tools":  # V4: the built-in tool-use set (always with the Kartivo KB)
        try:
            tool_cases = tools_mod.load_cases()
        except tools_mod.DatasetProblem as exc:
            raise JobFailed(str(exc)) from None
        return tool_cases, tools_mod.tool_files, tools_mod.dataset_info(), {}  # type: ignore[return-value]
    if run.dataset_key == "memory":  # V5: the built-in memory scenarios (no knowledge base needed)
        try:
            memory_cases = memory_mod.load_cases()
        except memory_mod.DatasetProblem as exc:
            raise JobFailed(str(exc)) from None
        return memory_cases, (lambda _tmp: []), memory_mod.dataset_info(), {}  # type: ignore[return-value]
    if run.dataset_key == "kartivo":
        cases = run_mod.kartivo_cases()
        info = {
            "name": "Kartivo",
            "dataset_sha": run_mod.sha(run_mod.KARTIVO / "dataset.yaml"),
            "kb_sha": run_mod.sha(run_mod.KARTIVO / "kb"),
        }
        return cases, run_mod.kartivo_files, info, {}
    dataset_id = uuid.UUID(run.dataset_key)
    async with sessionmaker() as db:
        dataset = await db.get(EvalDataset, dataset_id)
        if dataset is None:
            raise JobFailed("This test set was deleted.")
        cases = await dataset_cases(db, dataset_id)
        problems = validate_against(cases, await live_sources(db), require_standalone=False)
        if problems:
            raise JobFailed("The test set has problems; fix them first:\n" + "\n".join(problems[:20]))
        files_for, kb_sha, n_docs = await live_kb_files(db, settings)
        if not n_docs:
            raise JobFailed("The knowledge base has no indexed, enabled documents.")
        store = RuntimeSettingsStore(settings, _registry(settings), DEFAULT_ORG_ID)
        live = await store.load(db)
    info = {
        "name": dataset.name,
        "dataset_sha": _sha([c.__dict__ for c in cases]),
        "kb_sha": kb_sha,
    }
    assistant = {k: getattr(live, k) for k in ASSISTANT_FIELDS}
    return cases, files_for, info, assistant


def _registry(settings: Settings):
    from app.providers.registry import ModelRegistry

    return ModelRegistry.load(default_override=settings.default_model)


# ------------------------------------------------------------------ progress and results


class RowProgress:
    """Writes progress to the run's row (throttled) and stops the job when an admin cancels it."""

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], run_id: uuid.UUID, batch: int, batches: int
    ) -> None:
        self.sm, self.run_id, self.batch, self.batches = sessionmaker, run_id, batch, batches
        self._last = 0.0
        self._phase = ""

    async def __call__(self, phase: str, done: int, total: int) -> None:
        now = time.monotonic()
        if phase == self._phase and now - self._last < PROGRESS_EVERY_S and done != total:
            return
        self._phase, self._last = phase, now
        async with self.sm() as db:
            status = await db.scalar(select(EvalRun.status).where(EvalRun.id == self.run_id))
            if status == "cancelling":
                raise Cancelled
            await db.execute(
                update(EvalRun)
                .where(EvalRun.id == self.run_id)
                .values(
                    progress={
                        "phase": phase,
                        "done": done,
                        "total": total,
                        "batch": self.batch + 1,
                        "batches": self.batches,
                    }
                )
            )
            await db.commit()


async def record_tokens(
    db: AsyncSession, run: EvalRun, tokens: int, provider: str | None, model: str | None
) -> None:
    """Evaluation tokens appear on the Usage page as kind 'eval' (not counted in the daily chat limit)."""
    if tokens and run.created_by:
        db.add(
            LlmCall(
                user_id=run.created_by,
                provider=provider or "unknown",
                model=model or "unknown",
                total_tokens=tokens,
                usage_source="provider",
                status="complete",
                kind="eval",
                request_id=f"eval:{run.id}",
            )
        )


async def finish(
    db: AsyncSession, run_id: uuid.UUID, result: dict[str, Any], *, status: str, error: str | None = None
) -> None:
    await db.execute(
        update(EvalRun)
        .where(EvalRun.id == run_id)
        .values(
            status=status,
            result=result,
            summary=result.get("summary"),
            error=error,
            finished_at=func.now(),
            progress={"phase": "done"},
        )
    )


async def fail(sessionmaker: async_sessionmaker[AsyncSession], run_id: uuid.UUID, message: str) -> None:
    async with sessionmaker() as db:
        await db.execute(
            update(EvalRun)
            .where(EvalRun.id == run_id, EvalRun.status.in_(("running", "cancelling")))
            .values(status="failed", error=message[:4000], finished_at=func.now())
        )
        await db.commit()


# ------------------------------------------------------------------ one job


def batches_of(case_ids: list[str], kind: str) -> list[list[str]]:
    size = {"answers": BATCH_SIZE, "tools": tools_mod.BATCH_SIZE, "memory": memory_mod.BATCH_SIZE}.get(kind)
    if size is None:
        return [case_ids]
    return [case_ids[i : i + size] for i in range(0, len(case_ids), size)] or [[]]


async def execute(
    run_id: uuid.UUID, batch: int = 0, *, database_url: str | None = None, storage_dir: str | None = None
) -> int:
    """Run one job (or one batch of it) and save the outcome on its row. Keyword arguments: tests only."""
    settings = Settings(**({"storage_dir": storage_dir} if storage_dir else {}))
    engine = create_async_engine(database_url or settings.database_url, pool_size=2, max_overflow=0)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sm() as db:
            run = await db.get(EvalRun, run_id)
        if run is None or run.status != "running":
            return 0
        try:
            return await _execute(sm, run, batch, settings)
        except Cancelled:
            async with sm() as db:
                await db.execute(
                    update(EvalRun)
                    .where(EvalRun.id == run_id)
                    .values(status="cancelled", finished_at=func.now())
                )
                await db.commit()
            return 3
        except (
            JobFailed,
            run_mod.DatasetProblems,
            answers_mod.ProviderMissing,
            tools_mod.DatasetProblem,
            memory_mod.DatasetProblem,
        ) as exc:
            await fail(sm, run_id, str(exc))
            return 1
        except SystemExit as exc:  # the harness reports set-up problems this way
            await fail(sm, run_id, str(exc) or "The evaluation stopped.")
            return 1
        except Exception as exc:
            await fail(sm, run_id, f"{type(exc).__name__}: {exc}")
            raise
    finally:
        await engine.dispose()


async def _execute(sm: async_sessionmaker[AsyncSession], run: EvalRun, batch: int, settings: Settings) -> int:
    cases, files_for, info, assistant = await load_dataset(sm, run, settings)
    by_id = {c.id: c for c in cases}
    case_ids = [cid for cid in run.config.get("case_ids") or [c.id for c in cases] if cid in by_id]
    if not case_ids:
        raise JobFailed("None of the selected cases exist in the test set.")
    info["subset"] = len(case_ids) != len(cases)
    groups = batches_of(case_ids, run.kind)
    progress = RowProgress(sm, run.id, batch, len(groups))
    techniques = {**assistant, **(run.config.get("techniques") or {})}
    selected = [by_id[cid] for cid in groups[batch]]

    if run.kind == "retrieval":
        result = await run_mod.evaluate_retrieval(
            selected, files_for, label=run.label, techniques=techniques, progress=progress, dataset=info
        )
        tokens = result.pop("tokens_used", 0)
        async with sm() as db:
            await finish(db, run.id, result, status="succeeded")
            await db.execute(update(EvalRun).where(EvalRun.id == run.id).values(tokens_used=tokens))
            await record_tokens(
                db, run, tokens, settings.provider, (result["config"].get("rewrite") or {}).get("model")
            )
            await db.commit()
        return 0

    evaluate = {"tools": tools_mod.evaluate_tools, "memory": memory_mod.evaluate_memory}.get(
        run.kind, answers_mod.evaluate_answers
    )
    merge = {"tools": tools_mod.merge_batches, "memory": memory_mod.merge_batches}.get(
        run.kind, answers_mod.merge_batches
    )
    result = await evaluate(
        selected,
        files_for,
        label=run.label,
        techniques=techniques,
        progress=progress,
        dataset=info,
        subset_name=f"{len(case_ids)} cases",
    )
    tokens = result["summary"].get("tokens_total", 0)
    async with sm() as db:
        row = await db.get(EvalRun, run.id, with_for_update=True)
        parts = [*((row.result or {}).get("batches") or []), result]
        stopped = result["run"].get("stopped")
        row.tokens_used = (row.tokens_used or 0) + tokens
        await record_tokens(
            db,
            run,
            tokens,
            result["config"].get("provider"),
            result["config"].get("answer_model") or result["config"].get("model"),
        )
        if stopped or len(parts) == len(groups):
            merged = merge(parts, case_ids, run.label)
            merged["config"]["subset"] = f"{len(case_ids)} cases"
            row.result, row.summary = merged, merged["summary"]
            row.status = "failed" if stopped else "succeeded"
            row.error = f"Stopped early: {stopped}" if stopped else None
            row.finished_at = datetime.now(UTC)
            row.progress = {"phase": "done"}
        else:
            row.result = {"batches": parts}
        await db.commit()
    return 0


def cli() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("run_id", type=uuid.UUID)
    parser.add_argument("--batch", type=int, default=0)
    args = parser.parse_args()
    sys.exit(asyncio.run(execute(args.run_id, args.batch)))


if __name__ == "__main__":
    cli()
