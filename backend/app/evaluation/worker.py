"""The evaluation worker (V3.5, docs/decisions.md #70): runs evaluations queued from the admin panel.

    python -m app.evaluation.worker          (the `eval-worker` service in docker-compose.yml)

A separate container, so a run's second embedder, reranker and app never share the API's 2 GB, and a crash
can't take chat down. One job at a time; each job (each batch of answer cases) is its own process, so its
memory is returned when it ends. An admin's cancel marks the row `cancelling`; the worker then stops the
process. At start, rows left `running` by a previous worker are marked failed, and saved results files in
docs/eval/results/ are imported once as history.

The API knows the worker is alive from its database connection (application_name `eval-worker`).
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import uuid

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.logging import configure_logging, get_logger
from app.db.models import EvalRun
from app.evaluation.history import import_results
from app.evaluation.jobs import batches_of

log = get_logger(__name__)

APPLICATION_NAME = "eval-worker"
POLL_S = 2.0


async def recover(sm: async_sessionmaker[AsyncSession]) -> None:
    async with sm() as db:
        await db.execute(
            update(EvalRun)
            .where(EvalRun.status.in_(("running", "cancelling")))
            .values(
                status="failed",
                error="Interrupted: the evaluation worker restarted.",
                finished_at=text("now()"),
            )
        )
        await db.commit()


async def claim(sm: async_sessionmaker[AsyncSession]) -> EvalRun | None:
    async with sm() as db:
        run = await db.scalar(
            select(EvalRun)
            .where(EvalRun.status == "queued")
            .order_by(EvalRun.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if run is None:
            return None
        run.status, run.started_at = "running", await db.scalar(text("SELECT now()"))
        run.progress = {"phase": "starting"}
        await db.commit()
        return run


async def status_of(sm: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> str | None:
    async with sm() as db:
        return await db.scalar(select(EvalRun.status).where(EvalRun.id == run_id))


async def run_process(sm: async_sessionmaker[AsyncSession], run_id: uuid.UUID, batch: int) -> int:
    """One job process; killed if an admin cancels meanwhile."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "app.evaluation.jobs", str(run_id), "--batch", str(batch)
    )
    while True:
        try:
            return await asyncio.wait_for(proc.wait(), timeout=POLL_S)
        except TimeoutError:
            if await status_of(sm, run_id) == "cancelling":
                proc.send_signal(signal.SIGTERM)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=10)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                return -1


async def execute(sm: async_sessionmaker[AsyncSession], run: EvalRun) -> None:
    case_ids = run.config.get("case_ids") or []
    groups = batches_of(case_ids, run.kind) if case_ids else [[]]
    log.info("eval.started", run_id=str(run.id), kind=run.kind, batches=len(groups))
    code = 0
    for batch in range(len(groups)):
        code = await run_process(sm, run.id, batch)
        if await status_of(sm, run.id) != "running":
            break
    async with sm() as db:
        if await status_of(sm, run.id) == "cancelling":
            await db.execute(
                update(EvalRun)
                .where(EvalRun.id == run.id)
                .values(status="cancelled", finished_at=text("now()"))
            )
        await db.execute(  # a process that died without saving anything
            update(EvalRun)
            .where(EvalRun.id == run.id, EvalRun.status == "running")
            .values(
                status="failed",
                error=f"The evaluation process exited unexpectedly (code {code}). See the eval-worker logs.",
                finished_at=text("now()"),
            )
        )
        await db.commit()
    log.info("eval.finished", run_id=str(run.id), status=await status_of(sm, run.id))


async def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_async_engine(
        settings.database_url,
        pool_size=2,
        connect_args={"server_settings": {"application_name": APPLICATION_NAME}},
    )
    sm = async_sessionmaker(engine, expire_on_commit=False)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass
    ready = False
    while not stop.is_set():
        try:
            if not ready:  # the API runs the migrations; wait for them
                await recover(sm)
                imported = await import_results(sm, os.environ.get("EVAL_RESULTS_DIR"))
                log.info("eval.worker_ready", imported=imported)
                ready = True
            # Keep one connection open: it is how the API sees that the worker is alive.
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
                run = await claim(sm)
                if run is not None:
                    await execute(sm, run)
                    continue
        except Exception as exc:
            log.warning("eval.worker_error", error_type=type(exc).__name__, error=str(exc)[:300])
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_S)
        except TimeoutError:
            pass
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
