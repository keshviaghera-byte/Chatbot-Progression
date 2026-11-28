"""Safe embedding-model switch (docs/v2-architecture.md §8.4, idea C).

1. Start: the target model is loaded and checked (bundled, 384 dimensions), `target` is saved and every
   document with a live index gets a `model_switch` job. Search keeps using the active model throughout.
2. Each job adds the target model's chunks next to the active ones (index jobs meanwhile write both).
3. When every live document has target chunks and no job is running, ONE transaction promotes the
   target, deletes the old model's chunks, updates each document's index config and writes the audit
   event; then the query embedder is swapped in memory (single process, decision #8).
4. A failed job makes the switch wait: retry it, or cancel (target chunks deleted, target cleared).
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any

import anyio
from sqlalchemy import delete, exists, func, select, update

from app.admin.audit import record
from app.admin.runtime import RuntimeSettingsStore, SettingsConflict
from app.core.errors import AppError
from app.core.logging import get_logger
from app.db.models import EMBEDDING_DIM, Document, DocumentChunk
from app.embeddings import build_embedder
from app.embeddings.base import Embedder
from app.ingestion.runner import index_config

if TYPE_CHECKING:
    from fastapi import FastAPI

log = get_logger(__name__)


def _in_progress() -> AppError:
    return AppError(
        "model_switch_in_progress",
        "An embedding-model switch is already in progress. Wait for it to finish, or cancel it.",
        status_code=409,
    )


def _not_available(model: str) -> AppError:
    return AppError(
        "model_not_available",
        f"The embedding model {model!r} can't be used. Only models bundled in the image, with "
        f"{EMBEDDING_DIM} dimensions, can be selected.",
        status_code=422,
    )


class ModelSwitcher:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self._lock = asyncio.Lock()  # one start/finish/cancel at a time

    # ------------------------------------------------------------------ shortcuts

    @property
    def _store(self) -> RuntimeSettingsStore:
        return self.app.state.runtime

    @property
    def _runner(self):
        return self.app.state.runner

    @property
    def _sessionmaker(self):
        return self.app.state.db.sessionmaker

    @property
    def active(self) -> str | None:
        return self._runner.active_model if self._runner else None

    @property
    def target(self) -> str | None:
        return self._store.current.embedding_model_target

    # ------------------------------------------------------------------ loading

    async def load(self, model: str) -> Embedder:
        settings = self.app.state.settings
        if model not in settings.bundled_embedding_models:
            raise _not_available(model)
        try:
            embedder = await anyio.to_thread.run_sync(build_embedder, settings, model)
        except Exception as exc:
            log.warning("embedding.switch_load_failed", model=model, error_type=type(exc).__name__)
            raise _not_available(model) from None
        if embedder.dim != EMBEDDING_DIM:
            raise _not_available(model)  # a different dimension needs a migration (docs/embeddings.md)
        return embedder

    async def resume(self) -> None:
        """At startup: a switch that was running continues (the target model is loaded again)."""
        target = self.target
        if not target or self._runner is None:
            return
        try:
            self._runner.target_embedder = await self.load(target)
            log.info("embedding.switch_resumed", target=target)
        except AppError:
            log.error("embedding.switch_target_unavailable", target=target)
            return
        await self.maybe_finish()

    # ------------------------------------------------------------------ status

    async def status(self, db) -> dict[str, Any]:
        out: dict[str, Any] = {
            "active": self.active,
            "target": self.target,
            "bundled": self.app.state.settings.bundled_embedding_models,
            "target_loaded": bool(self._runner and self._runner.target_embedder),
            "progress": None,
        }
        if self.target:
            live = Document.indexed_at.is_not(None)
            has_target = exists().where(
                DocumentChunk.document_id == Document.id, DocumentChunk.embedding_model == self.target
            )
            out["progress"] = {
                "total": await db.scalar(select(func.count()).select_from(Document).where(live)) or 0,
                "done": await db.scalar(select(func.count()).select_from(Document).where(live, has_target))
                or 0,
                "failed": await db.scalar(
                    select(func.count())
                    .select_from(Document)
                    .where(
                        live, ~has_target, Document.job_kind == "model_switch", Document.status == "failed"
                    )
                )
                or 0,
                "retrying": await db.scalar(
                    select(func.count())
                    .select_from(Document)
                    .where(
                        live,
                        Document.job_kind == "model_switch",
                        Document.status == "queued",
                        Document.error_code.is_not(None),
                    )
                )
                or 0,
            }
        return out

    # ------------------------------------------------------------------ start

    async def start(self, db, model: str, actor_id: uuid.UUID) -> None:
        async with self._lock:
            store = self._store
            await store.load(db)
            current = store.current
            if current.embedding_model_target:
                raise _in_progress()
            if model == self.active:
                raise _not_available(model)
            embedder = await self.load(model)
            new = current.model_copy(
                update={"embedding_model_active": self.active, "embedding_model_target": model}
            )
            try:
                version = await store.save(db, new, expected_version=store.version, actor_id=actor_id)
            except SettingsConflict:
                await db.rollback()
                raise _in_progress() from None
            result = await db.execute(
                update(Document)
                .where(Document.indexed_at.is_not(None), Document.status.not_in(("queued", "processing")))
                .values(
                    status="queued",
                    stage=None,
                    job_kind="model_switch",
                    run_attempts=0,
                    error_code=None,
                    available_at=func.now(),
                )
            )
            queued = result.rowcount or 0
            await record(
                db,
                "embedding.switch_start",
                actor_id,
                "settings",
                None,
                {"from": self.active, "to": model, "documents": queued},
            )
            await db.commit()
            store.applied(new, version)
            self._runner.target_embedder = embedder
            self._runner.wake()
            log.info("embedding.switch_started", source=self.active, target=model, documents=queued)
        await self.maybe_finish()

    # ------------------------------------------------------------------ finish

    async def maybe_finish(self) -> bool:
        """Promote the target once every live document has its chunks and no job is running."""
        target = self.target
        runner = self._runner
        if not target or runner is None or runner.target_embedder is None:
            return False
        async with self._lock, self._sessionmaker() as db:
            missing = await db.scalar(
                select(func.count())
                .select_from(Document)
                .where(
                    Document.indexed_at.is_not(None),
                    ~exists().where(
                        DocumentChunk.document_id == Document.id, DocumentChunk.embedding_model == target
                    ),
                )
            )
            busy = await db.scalar(
                select(func.count())
                .select_from(Document)
                .where(Document.status.in_(("queued", "processing")))
            )
            if missing or busy:
                return False
            store = self._store
            await store.load(db)
            if store.current.embedding_model_target != target:
                return False
            previous = self.active
            new = store.current.model_copy(
                update={"embedding_model_active": target, "embedding_model_target": None}
            )
            try:
                version = await store.save(db, new, expected_version=store.version, actor_id=None)
            except SettingsConflict:
                await db.rollback()
                return False  # an admin saved settings meanwhile; the next job tries again
            removed = await db.execute(delete(DocumentChunk).where(DocumentChunk.embedding_model != target))
            await db.execute(
                update(Document)
                .where(Document.indexed_at.is_not(None))
                .values(index_config=index_config(self.app.state.settings, target))
            )
            await record(
                db,
                "embedding.switch_done",
                None,
                "settings",
                None,
                {"from": previous, "to": target, "chunks_removed": removed.rowcount or 0},
            )
            await db.commit()
            store.applied(new, version)
            runner.embedder, runner.target_embedder = runner.target_embedder, None
            self.app.state.embedder = runner.embedder  # chat and the playground read it per request
            log.info("embedding.switch_done", source=previous, target=target)
            return True

    # ------------------------------------------------------------------ cancel and retry

    async def cancel(self, db, actor_id: uuid.UUID) -> None:
        async with self._lock:
            store = self._store
            await store.load(db)
            target = store.current.embedding_model_target
            if not target:
                raise AppError(
                    "no_model_switch", "No embedding-model switch is in progress.", status_code=409
                )
            new = store.current.model_copy(update={"embedding_model_target": None})
            try:
                version = await store.save(db, new, expected_version=store.version, actor_id=actor_id)
            except SettingsConflict:
                await db.rollback()
                raise AppError(
                    "settings_conflict",
                    "Settings changed meanwhile. Try again.",
                    status_code=409,
                    retryable=True,
                ) from None
            removed = await db.execute(delete(DocumentChunk).where(DocumentChunk.embedding_model == target))
            # Pending switch jobs end; their documents still have the active index (a running job is fenced).
            await db.execute(
                update(Document)
                .where(Document.job_kind == "model_switch", Document.indexed_at.is_not(None))
                .where(Document.status.in_(("queued", "processing", "failed")))
                .values(status="indexed", stage=None, error_code=None, run_attempts=0, job_kind="reindex")
            )
            await record(
                db,
                "embedding.switch_cancel",
                actor_id,
                "settings",
                None,
                {"target": target, "chunks_removed": removed.rowcount or 0},
            )
            await db.commit()
            store.applied(new, version)
            self._runner.target_embedder = None
            log.info("embedding.switch_cancelled", target=target)

    async def retry_failed(self, db) -> int:
        if not self.target:
            raise AppError("no_model_switch", "No embedding-model switch is in progress.", status_code=409)
        result = await db.execute(
            update(Document)
            .where(Document.job_kind == "model_switch", Document.status.in_(("failed", "queued")))
            .values(status="queued", stage=None, run_attempts=0, error_code=None, available_at=func.now())
        )
        await db.commit()
        self._runner.wake()
        return result.rowcount or 0
