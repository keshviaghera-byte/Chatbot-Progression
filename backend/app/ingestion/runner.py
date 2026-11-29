"""In-process ingestion job runner (docs/v2-architecture.md §7, owner decision O11).

- Jobs are rows of `documents` with status `queued`. They are claimed with FOR UPDATE SKIP LOCKED
  (attachments first), each claim bumps `claim_token`, and every later write is fenced on it: a job
  whose document was deleted, re-queued or reset can't save anything.
- Extraction runs in a sandboxed subprocess; cleaning, chunking and embedding run in a thread, so chat
  keeps streaming while a document is processed.
- At startup, rows still `processing` belong to a run that died (single process): they are re-queued
  with backoff, or failed after INGEST_MAX_ATTEMPTS. On shutdown the current job is put back to `queued`.
- A supervisor restarts the loop if it crashes; storage hygiene runs at startup and hourly.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models import EMBEDDING_DIM, Document, DocumentChunk, DocumentPage
from app.documents.service import KB, limits_for
from app.documents.storage import Storage
from app.embeddings.base import Embedder
from app.ingestion.chunking import CHUNKER_VERSION, chunk_pages
from app.ingestion.cleaning import CLEANER_VERSION, clean_pages
from app.ingestion.extract_client import ExtractionError, extract_file

log = get_logger(__name__)

# Codes that will never succeed on a retry; everything else is retried with backoff.
PERMANENT = frozenset(
    {
        "encrypted_pdf",
        "corrupt_file",
        "too_many_pages",
        "too_much_content",
        "no_extractable_text",
        "file_missing",
    }
)
PURGE_INTERVAL_S = 3600
QUEUED_WITHOUT_FILE_S = 600


def index_config(settings: Settings, embedding_model: str) -> dict[str, Any]:
    return {
        "cleaner_version": CLEANER_VERSION,
        "chunker_version": CHUNKER_VERSION,
        "target_tokens": settings.chunk_target_tokens,
        "overlap_tokens": settings.chunk_overlap_tokens,
        "max_tokens": settings.chunk_max_tokens,
        "embedding_model": embedding_model,
        "dim": EMBEDDING_DIM,
    }


def index_version(config: dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps(config, sort_keys=True).encode()).hexdigest()[:16]


class Fenced(Exception):
    """The job lost its claim (document deleted, re-queued or reset): stop and discard."""


@dataclass
class Claim:
    id: uuid.UUID
    token: int
    job_kind: str
    run_attempts: int


class IngestionRunner:
    def __init__(
        self,
        *,
        settings: Settings,
        sessionmaker: async_sessionmaker[AsyncSession],
        storage: Storage,
        embedder: Embedder | None,
    ) -> None:
        self.settings = settings
        self.sessionmaker = sessionmaker
        self.storage = storage
        self.embedder = embedder
        # During an embedding-model switch (§8.4): the target model. `model_switch` jobs add its chunks;
        # index jobs write both models' chunks so nothing indexed meanwhile is missing afterwards.
        self.target_embedder: Embedder | None = None
        # Called after every job (the switcher finishes a switch once nothing is pending).
        self.after_job: Callable[[], Awaitable[None]] | None = None
        self.wakeup = asyncio.Event()
        self.state = "disabled"
        self._task: asyncio.Task[None] | None = None
        self._current: Claim | None = None
        self._semaphore = asyncio.Semaphore(settings.ingest_concurrency)
        self._last_purge = 0.0

    # ------------------------------------------------------------------ configuration

    @property
    def active_model(self) -> str | None:
        return self.embedder.name if self.embedder else None

    def current_config(self) -> dict[str, Any] | None:
        return index_config(self.settings, self.active_model) if self.active_model else None

    def is_outdated(self, doc: Document) -> bool:
        current = self.current_config()
        return bool(current and doc.index_config is not None and doc.index_config != current)

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        await self.recover()
        if not self.settings.ingest_enabled or self.embedder is None:
            self.state = "disabled" if not self.settings.ingest_enabled else "no_embedder"
            return
        self._task = asyncio.create_task(self._supervise(), name="ingestion-runner")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._task
        self._task = None
        self.state = "stopped"

    def wake(self) -> None:
        self.wakeup.set()

    async def _supervise(self) -> None:
        backoff = 1.0
        while True:
            try:
                self.state = "ok"
                await self._loop()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.state = "restarting"
                log.exception("ingest.runner_crashed", error_type=type(exc).__name__)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _loop(self) -> None:
        while True:
            if time.monotonic() - self._last_purge > PURGE_INTERVAL_S:
                await self.purge_orphans()
            worked = await self.process_next()
            if worked:
                continue
            self.wakeup.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.wakeup.wait(), timeout=self.settings.ingest_poll_s)

    # ------------------------------------------------------------------ recovery and hygiene

    async def recover(self) -> int:
        """Single process: anything still `processing` at startup was interrupted (§7.1)."""
        try:
            async with self.sessionmaker() as db:
                result = await db.execute(
                    text(
                        """
                        UPDATE documents SET
                          status = CASE WHEN run_attempts >= :max THEN 'failed' ELSE 'queued' END,
                          error_code = CASE WHEN run_attempts >= :max THEN 'processing_interrupted'
                                            ELSE error_code END,
                          stage = NULL,
                          available_at = now() + make_interval(secs => 5 * power(2, run_attempts)),
                          updated_at = now()
                        WHERE status = 'processing'
                        """
                    ),
                    {"max": self.settings.ingest_max_attempts},
                )
                await db.commit()
                if result.rowcount:
                    log.warning("ingest.recovered", count=result.rowcount)
                return result.rowcount or 0
        except Exception as exc:
            log.warning("ingest.recover_failed", error_type=type(exc).__name__)
            return 0

    async def purge_orphans(self) -> dict[str, int]:
        """Storage hygiene (§6.4): old temp files, files without a row, rows without a file."""
        self._last_purge = time.monotonic()
        counts = {"temp": 0, "orphan_files": 0, "missing_files": 0}
        try:
            counts["temp"] = await anyio.to_thread.run_sync(self.storage.purge_temp)
            async with self.sessionmaker() as db:
                keys = set(await db.scalars(select(Document.storage_key)))
                cutoff = time.time() - 3600
                for key, path in await anyio.to_thread.run_sync(self.storage.iter_stored):
                    if key not in keys and path.stat().st_mtime < cutoff:
                        path.unlink(missing_ok=True)
                        counts["orphan_files"] += 1
                old = datetime.now(UTC) - timedelta(seconds=QUEUED_WITHOUT_FILE_S)
                for doc in await db.scalars(select(Document).where(Document.created_at < old)):
                    if self.storage.exists(doc.storage_key):
                        continue
                    counts["missing_files"] += 1
                    if doc.indexed_at is None and doc.status in ("queued", "failed"):
                        doc.status, doc.error_code = "failed", "file_missing"
                    elif not doc.warnings.get("file_missing"):
                        doc.warnings = {**doc.warnings, "file_missing": True}
                await db.commit()
        except Exception as exc:
            log.warning("storage.purge_failed", error_type=type(exc).__name__)
        if any(counts.values()):
            log.info("storage.purged", **counts)
        return counts

    # ------------------------------------------------------------------ claiming

    async def _claim(self) -> Claim | None:
        async with self.sessionmaker() as db:
            row = (
                await db.execute(
                    text(
                        """
                        UPDATE documents
                           SET status = 'processing', stage = 'extracting',
                               claim_token = claim_token + 1, run_attempts = run_attempts + 1,
                               updated_at = now()
                         WHERE id = (SELECT id FROM documents
                                      WHERE status = 'queued' AND available_at <= now()
                                      ORDER BY priority, created_at
                                      FOR UPDATE SKIP LOCKED LIMIT 1)
                        RETURNING id, claim_token, job_kind, run_attempts
                        """
                    )
                )
            ).first()
            await db.commit()
        return Claim(row.id, row.claim_token, row.job_kind, row.run_attempts) if row else None

    async def _fenced_update(self, claim: Claim, **values: Any) -> None:
        async with self.sessionmaker() as db:
            result = await db.execute(
                update(Document)
                .where(
                    Document.id == claim.id,
                    Document.claim_token == claim.token,
                    Document.status == "processing",
                )
                .values(**values)
            )
            await db.commit()
        if result.rowcount == 0:
            raise Fenced

    # ------------------------------------------------------------------ one job

    async def process_next(self) -> bool:
        """Claim and process one queued document. Returns False when there was nothing to do."""
        if self.embedder is None:
            return False
        async with self._semaphore:
            claim = await self._claim()
            if claim is None:
                return False
            self._current = claim
            try:
                await self._process(claim)
            except Fenced:
                log.info("ingest.discarded", document_id=str(claim.id))
            except Exception as exc:  # e.g. the database dropped mid-job: retry later, never stay stuck
                log.exception(
                    "ingest.unexpected_error", document_id=str(claim.id), error_type=type(exc).__name__
                )
                with contextlib.suppress(Exception):
                    await self._fail(claim, "processing_interrupted")
            except asyncio.CancelledError:
                with anyio.CancelScope(shield=True):
                    await self._requeue(claim)
                raise
            finally:
                self._current = None
            if self.after_job is not None:
                try:
                    await self.after_job()
                except Exception as exc:
                    log.warning("ingest.after_job_failed", error_type=type(exc).__name__)
            return True

    async def _process(self, claim: Claim) -> None:
        async with self.sessionmaker() as db:
            doc = await db.get(Document, claim.id)
        if doc is None:
            raise Fenced
        log.info("ingest.claimed", document_id=str(doc.id), kind=doc.kind, attempt=claim.run_attempts)
        if claim.job_kind == "model_switch":
            try:
                await self._process_switch(claim, doc)
            except ExtractionError as exc:
                await self._fail(claim, exc.code)
            return
        limits = limits_for(doc.kind, self.settings)
        started = time.perf_counter()
        try:
            if not self.storage.exists(doc.storage_key):
                raise ExtractionError("file_missing")
            raw_pages = await extract_file(
                self.storage.path(doc.storage_key),
                kind="pdf" if doc.media_type == "application/pdf" else "text",
                max_pages=limits.max_pages,
                max_chars=limits.max_chars,
                memory_mb=self.settings.extract_memory_mb,
                timeout_s=self.settings.extract_timeout_s,
            )
            self._stage_done(doc, "extracting", started)
            await self._fenced_update(claim, stage="cleaning")
            cleaned = await anyio.to_thread.run_sync(clean_pages, raw_pages)
            if not any(p.text for p in cleaned.pages):
                raise ExtractionError("no_extractable_text")
            await self._fenced_update(claim, stage="chunking")
            assert self.embedder is not None
            pages = [(p.page, p.text) for p in cleaned.pages if p.text]
            chunks, vectors = await self._chunk_and_embed(claim, self.embedder, pages, limits.max_chunks)
            extra = None
            target = self.target_embedder
            if target is not None and target.name != self.embedder.name:
                extra = (target.name, *await self._chunk_and_embed(claim, target, pages, limits.max_chunks))
            await self._fenced_update(claim, stage="saving")
            await self._save(claim, doc, cleaned, chunks, vectors, extra=extra)
            log.info(
                "ingest.indexed",
                document_id=str(doc.id),
                pages=len(cleaned.pages),
                chunks=len(chunks),
                duration_ms=round((time.perf_counter() - started) * 1000),
            )
        except ExtractionError as exc:
            await self._fail(claim, exc.code)

    async def _chunk_and_embed(
        self, claim: Claim, embedder: Embedder, pages: list[tuple[int | None, str]], max_chunks: int
    ) -> tuple[list[Any], list[list[float]]]:
        """Chunk with this model's tokenizer and embed (in a thread, so chat keeps streaming)."""
        chunks = await anyio.to_thread.run_sync(
            lambda: chunk_pages(
                pages,
                count=embedder.count_tokens,
                target=self.settings.chunk_target_tokens,
                overlap=self.settings.chunk_overlap_tokens,
                max_tokens=self.settings.chunk_max_tokens,
            )
        )
        if not chunks:
            raise ExtractionError("no_extractable_text")
        if len(chunks) > max_chunks:
            raise ExtractionError("too_much_content")
        await self._fenced_update(claim, stage="embedding")
        texts = [
            f"{c.heading}\n{c.text}" if c.heading and not c.text.startswith(c.heading) else c.text
            for c in chunks
        ]
        try:
            vectors = await anyio.to_thread.run_sync(embedder.embed_documents, texts)
        except Exception as exc:
            log.warning("ingest.embedding_error", error_type=type(exc).__name__, model=embedder.name)
            raise ExtractionError("embedding_failed") from None
        return chunks, vectors

    async def _process_switch(self, claim: Claim, doc: Document) -> None:
        """A `model_switch` job (§8.4): chunks for the target model from the stored pages, added next to
        the active model's chunks, which keep answering until the switch completes."""
        target = self.target_embedder
        if target is None:  # the switch was cancelled, or the target model isn't loaded
            await self._fenced_update(claim, status="indexed", stage=None, error_code=None, run_attempts=0)
            return
        async with self.sessionmaker() as db:
            rows = (
                await db.execute(
                    select(DocumentPage.page_no, DocumentPage.text)
                    .where(DocumentPage.document_id == doc.id)
                    .order_by(DocumentPage.page_no)
                )
            ).all()
        pages = [(r.page_no, r.text) for r in rows if r.text]
        if not pages:
            raise ExtractionError("no_extractable_text")
        await self._fenced_update(claim, stage="chunking")
        chunks, vectors = await self._chunk_and_embed(
            claim, target, pages, limits_for(doc.kind, self.settings).max_chunks
        )
        await self._fenced_update(claim, stage="saving")
        async with self.sessionmaker() as db:
            locked = await self._lock_claim(db, claim)
            await db.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.document_id == locked.id, DocumentChunk.embedding_model == target.name
                )
            )
            db.add_all(self._chunk_rows(locked, chunks, vectors, target.name))
            locked.status, locked.stage, locked.error_code, locked.run_attempts = "indexed", None, None, 0
            await db.commit()
        log.info("ingest.model_switch_saved", document_id=str(doc.id), model=target.name, chunks=len(chunks))

    async def _lock_claim(self, db: AsyncSession, claim: Claim) -> Document:
        locked = await db.scalar(
            select(Document)
            .where(
                Document.id == claim.id,
                Document.claim_token == claim.token,
                Document.status == "processing",
            )
            .with_for_update()
        )
        if locked is None:
            raise Fenced
        return locked

    def _chunk_rows(
        self, doc: Document, chunks: list[Any], vectors: list[list[float]], model: str
    ) -> list[DocumentChunk]:
        version = index_version(index_config(self.settings, model))
        return [
            DocumentChunk(
                document_id=doc.id,
                organization_id=doc.organization_id,
                kind=doc.kind,
                conversation_id=doc.conversation_id,
                owner_user_id=doc.owner_user_id,
                ordinal=c.ordinal,
                page_start=c.page_start,
                page_end=c.page_end,
                heading=c.heading,
                text=c.text,
                token_count=c.token_count,
                embedding=v,
                embedding_model=model,
                index_version=version,
            )
            for c, v in zip(chunks, vectors, strict=True)
        ]

    def _stage_done(self, doc: Document, stage: str, started: float) -> None:
        log.info(
            "ingest.stage_done",
            document_id=str(doc.id),
            stage=stage,
            duration_ms=round((time.perf_counter() - started) * 1000),
        )

    async def _save(self, claim: Claim, doc: Document, cleaned, chunks, vectors, *, extra=None) -> None:
        """One fenced transaction: replace pages and chunks, mark indexed, complete a replacement (§7.3).
        `extra` = (model, chunks, vectors) for the switch target, saved alongside (§8.4)."""
        assert self.embedder is not None
        model = self.embedder.name
        config = index_config(self.settings, model)
        models = [model] + ([extra[0]] if extra else [])
        old_file: str | None = None
        async with self.sessionmaker() as db:
            locked = await self._lock_claim(db, claim)
            await db.execute(
                delete(DocumentChunk).where(
                    DocumentChunk.document_id == locked.id, DocumentChunk.embedding_model.in_(models)
                )
            )
            await db.execute(delete(DocumentPage).where(DocumentPage.document_id == locked.id))
            db.add_all(
                DocumentPage(document_id=locked.id, page_no=p.page, text=p.text) for p in cleaned.pages
            )
            db.add_all(self._chunk_rows(locked, chunks, vectors, model))
            if extra:
                db.add_all(self._chunk_rows(locked, extra[1], extra[2], extra[0]))
            locked.status, locked.stage, locked.error_code = "indexed", None, None
            locked.indexed_at = func.now()
            locked.index_config = config
            locked.warnings = {k: v for k, v in cleaned.warnings.items()}
            locked.page_count = len(cleaned.pages)
            locked.char_count = sum(len(p.text) for p in cleaned.pages)
            locked.chunk_count = len(chunks)
            locked.run_attempts = 0
            if locked.replaces_document_id is not None:
                old = await db.scalar(
                    select(Document)
                    .where(Document.id == locked.replaces_document_id, Document.kind == KB)
                    .with_for_update()
                )
                if old is not None:
                    old_file = old.storage_key
                    await db.delete(old)
            await db.commit()
        if old_file:
            self.storage.delete(old_file)

    async def _fail(self, claim: Claim, code: str) -> None:
        """Permanent errors fail at once; others retry with backoff until the attempt limit."""
        retry = code not in PERMANENT and claim.run_attempts < self.settings.ingest_max_attempts
        values: dict[str, Any] = {"stage": None, "updated_at": func.now()}
        if retry:
            values |= {
                "status": "queued",
                "available_at": func.now() + timedelta(seconds=5 * 2**claim.run_attempts),
                "error_code": code,
            }
        else:
            values |= {"status": "failed", "error_code": code}
        try:
            await self._fenced_update(claim, **values)
        except Fenced:
            return
        log.warning("ingest.failed", document_id=str(claim.id), error_code=code, will_retry=retry)

    async def _requeue(self, claim: Claim) -> None:
        """Shutdown during a job: hand it back so the next start picks it up at once (§7.1)."""
        with contextlib.suppress(Fenced, Exception):
            await self._fenced_update(
                claim,
                status="queued",
                stage=None,
                run_attempts=Document.run_attempts - 1,
                available_at=func.now(),
            )

    # ------------------------------------------------------------------ re-queueing


async def requeue(db: AsyncSession, doc: Document, *, job_kind: str = "reindex") -> None:
    """Queue a document again (re-index, retry). The previous index keeps answering meanwhile."""
    doc.status, doc.stage, doc.job_kind = "queued", None, job_kind
    doc.run_attempts = 0
    doc.available_at = func.now()
    doc.error_code = None


__all__ = ["IngestionRunner", "index_config", "index_version", "requeue"]
