"""Import saved results files (docs/eval/results/*.json) as evaluation runs, once each (V3.5).

So the Evaluations page shows the V2/V3 history (baseline, hybrid, reranker, …) next to new runs. Batch
files of a merged answers or tools run are skipped: the merged file holds the same cases.

    python -m app.evaluation.history [DIR]      (the worker also does this at start)
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.db.models import EvalRun

DEFAULT_DIR = Path("/docs/eval/results")
_BATCH = re.compile(r"-(answers|tools|memory)-.*-b\d+\.json$")


def run_from_file(path: Path, data: dict[str, Any]) -> EvalRun:
    kind = next((k for k in ("answers", "tools", "memory") if f"-{k}-" in path.name), "retrieval")
    run = data.get("run") or {}
    complete = run.get("complete", True) and not run.get("stopped")
    started = run.get("started_at")
    when = datetime.fromisoformat(started) if started else None
    times = {"created_at": when, "started_at": when, "finished_at": when} if when else {}
    return EvalRun(
        **times,
        kind=kind,
        # Retrieval and answers runs often share a label ("v3-final"): say which is which.
        label=(str(run.get("label") or path.stem) + (f" ({kind})" if kind != "retrieval" else ""))[:100],
        status="succeeded" if complete else "failed",
        source="import",
        dataset_key=kind if kind in ("tools", "memory") else "kartivo",
        dataset_name={"tools": "Tool use (built-in)", "memory": "Memory (built-in)"}.get(kind, "Kartivo"),
        config={"imported": True, "techniques": data.get("config") or {}},
        progress={"phase": "done"},
        summary=data.get("summary"),
        result=data,
        estimate={},
        tokens_used=int((data.get("summary") or {}).get("tokens_total") or 0),
        error=None if complete else f"Stopped early: {run.get('stopped')}",
        imported_from=path.name,
    )


async def import_results(sm: async_sessionmaker[AsyncSession], directory: str | Path | None = None) -> int:
    folder = Path(directory) if directory else DEFAULT_DIR
    if not folder.is_dir():
        return 0
    async with sm() as db:
        known = set(await db.scalars(select(EvalRun.imported_from).where(EvalRun.imported_from.is_not(None))))
        added = 0
        for path in sorted(folder.glob("*.json")):
            if path.name in known or _BATCH.search(path.name):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict) or "summary" not in data:
                continue
            db.add(run_from_file(path, data))
            added += 1
        await db.commit()
    return added


async def _main(directory: str | None) -> None:
    engine = create_async_engine(Settings().database_url)
    try:
        n = await import_results(async_sessionmaker(engine, expire_on_commit=False), directory)
        print(f"Imported {n} results file(s).")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main(sys.argv[1] if len(sys.argv) > 1 else None))
