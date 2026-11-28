"""Document service: create (validate, store, quota, duplicates), scoped lookups, delete.

docs/v2-architecture.md §4.3, §5.3, §6. Two strict lookups keep the scopes apart:
- `get_kb_document` only ever returns company documents (admin routes; a customer file's ID gives 404);
- `get_attachment` only returns a file of the caller's own conversation.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record
from app.admin.ids import DEFAULT_ORG_ID
from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import AppSettings, Conversation, Document, Membership, Message, MessageSource
from app.documents.storage import Storage
from app.documents.upload import ReceivedFile
from app.documents.validation import (
    clean_filename,
    extension_of,
    sniff,
    title_from_filename,
    unsupported_type,
)

KB = "knowledge_base"
ATT = "attachment"
DELETED_FILE_TITLE = "Deleted file"


@dataclass(frozen=True)
class Limits:
    max_file_bytes: int
    max_pages: int
    max_chars: int
    max_chunks: int


def limits_for(kind: str, settings: Settings) -> Limits:
    if kind == KB:
        return Limits(
            settings.kb_max_file_mb * 1024 * 1024,
            settings.kb_max_pages,
            settings.max_extracted_chars_kb,
            settings.kb_max_chunks_per_doc,
        )
    return Limits(
        settings.att_max_file_mb * 1024 * 1024,
        settings.att_max_pages,
        settings.max_extracted_chars_att,
        settings.att_max_chunks_per_doc,
    )


def not_found() -> AppError:
    return AppError("not_found", "Document not found.", status_code=404)


def quota_exceeded(message: str, limit: str) -> AppError:
    return AppError("quota_exceeded", message, status_code=409, details={"limit": limit})


# ------------------------------------------------------------------------ scoped lookups


async def get_kb_document(db: AsyncSession, document_id: uuid.UUID, *, for_update: bool = False) -> Document:
    stmt = select(Document).where(
        Document.id == document_id, Document.kind == KB, Document.organization_id == DEFAULT_ORG_ID
    )
    if for_update:
        stmt = stmt.with_for_update()
    doc = await db.scalar(stmt)
    if doc is None:
        raise not_found()
    return doc


async def get_attachment(
    db: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    document_id: uuid.UUID,
    for_update: bool = False,
) -> Document:
    stmt = select(Document).where(
        Document.id == document_id,
        Document.kind == ATT,
        Document.owner_user_id == owner_user_id,
        Document.conversation_id == conversation_id,
    )
    if for_update:
        stmt = stmt.with_for_update()
    doc = await db.scalar(stmt)
    if doc is None:
        raise not_found()
    return doc


async def owned_conversation(
    db: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, *, for_update: bool = False
) -> Conversation:
    stmt = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.user_id == user_id,
        Conversation.deleted_at.is_(None),
    )
    if for_update:
        stmt = stmt.with_for_update()
    conv = await db.scalar(stmt)
    if conv is None:
        raise AppError("not_found", "Conversation not found.", status_code=404)
    return conv


# ------------------------------------------------------------------------ quotas


async def _kb_usage(db: AsyncSession) -> tuple[int, int]:
    count, total = (
        await db.execute(
            select(func.count(), func.coalesce(func.sum(Document.size_bytes), 0)).where(
                Document.kind == KB, Document.organization_id == DEFAULT_ORG_ID
            )
        )
    ).one()
    return int(count), int(total)


async def _attachment_usage(db: AsyncSession, user_id: uuid.UUID) -> tuple[int, int]:
    count, total = (
        await db.execute(
            select(func.count(), func.coalesce(func.sum(Document.size_bytes), 0)).where(
                Document.kind == ATT, Document.owner_user_id == user_id
            )
        )
    ).one()
    return int(count), int(total)


async def precheck_quota(
    db: AsyncSession, settings: Settings, *, kind: str, user_id: uuid.UUID, conversation_id: uuid.UUID | None
) -> None:
    """Fail fast before reading the body. The authoritative check runs again under locks (§6.2)."""
    await _check_quota(db, settings, kind=kind, user_id=user_id, conversation_id=conversation_id, incoming=0)


async def _check_quota(
    db: AsyncSession,
    settings: Settings,
    *,
    kind: str,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID | None,
    incoming: int,
) -> None:
    if kind == KB:
        count, total = await _kb_usage(db)
        if count >= settings.kb_max_documents:
            raise quota_exceeded(
                f"The knowledge base is full ({settings.kb_max_documents} documents).", "kb_documents"
            )
        if total + incoming > settings.kb_max_total_mb * 1024 * 1024:
            raise quota_exceeded(f"The knowledge base is full ({settings.kb_max_total_mb} MB).", "kb_storage")
        return
    in_chat = await db.scalar(
        select(func.count()).where(Document.kind == ATT, Document.conversation_id == conversation_id)
    )
    if in_chat >= settings.att_max_per_chat:
        raise quota_exceeded(f"A chat can have at most {settings.att_max_per_chat} files.", "files_per_chat")
    count, total = await _attachment_usage(db, user_id)
    if count >= settings.att_max_per_user:
        raise quota_exceeded(
            f"You can keep at most {settings.att_max_per_user} files. Remove some in My files.",
            "files_per_user",
        )
    if total + incoming > settings.att_max_total_mb_per_user * 1024 * 1024:
        raise quota_exceeded(
            f"Your files can use at most {settings.att_max_total_mb_per_user} MB. Remove some in My files.",
            "storage_per_user",
        )


# ------------------------------------------------------------------------ create


async def create_document(
    db: AsyncSession,
    settings: Settings,
    storage: Storage,
    received: ReceivedFile,
    *,
    kind: str,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID | None = None,
    category: str | None = None,
    replaces: Document | None = None,
    wake: Callable[[], None] | None = None,
) -> Document:
    """Validate the received file, move it into place (before the commit), then insert the row under
    locks with the quota and duplicate checks. Any failure removes the stored file (§6.2)."""
    temp = received.path
    stored_key: str | None = None
    try:
        if received.size == 0:
            raise AppError("empty_file", "This file is empty.", status_code=422)
        filename = clean_filename(received.filename, extension_of(received.filename) or ".txt")
        if extension_of(filename) != extension_of(received.filename or ""):
            raise unsupported_type()
        sniffed = sniff(received.head, filename, lambda: Path(temp).read_bytes())

        doc_id = uuid.uuid4()
        stored_key = Storage.key(kind, doc_id)
        storage.move_into_place(temp, stored_key)  # before the commit: no queued row without its file

        # Locks in a fixed order (no deadlocks): attachments -> membership, then conversation; KB -> settings.
        if kind == ATT:
            await db.execute(select(Membership).where(Membership.user_id == user_id).with_for_update())
            await owned_conversation(db, user_id, conversation_id, for_update=True)  # type: ignore[arg-type]
        else:
            await db.execute(
                select(AppSettings).where(AppSettings.organization_id == DEFAULT_ORG_ID).with_for_update()
            )
        await _check_quota(
            db, settings, kind=kind, user_id=user_id, conversation_id=conversation_id, incoming=received.size
        )
        dup_filter = (
            (Document.kind == KB) & (Document.organization_id == DEFAULT_ORG_ID)
            if kind == KB
            else (Document.kind == ATT) & (Document.conversation_id == conversation_id)
        )
        existing = await db.scalar(select(Document).where(dup_filter, Document.sha256 == received.sha256))
        if existing is not None:
            raise _duplicate(existing)

        doc = Document(
            id=doc_id,
            organization_id=DEFAULT_ORG_ID,
            kind=kind,
            owner_user_id=user_id if kind == ATT else None,
            conversation_id=conversation_id if kind == ATT else None,
            uploaded_by=user_id,
            title=replaces.title if replaces else (title_from_filename(filename) if kind == KB else filename),
            filename=filename,
            media_type=sniffed.media_type,
            size_bytes=received.size,
            sha256=received.sha256,
            storage_key=stored_key,
            category=(replaces.category if replaces else category) if kind == KB else None,
            enabled=replaces.enabled if replaces else True,
            replaces_document_id=replaces.id if replaces else None,
            status="queued",
            priority=0 if kind == ATT else 1,
            job_kind="index",
            warnings={},
        )
        db.add(doc)
        if kind == KB:
            action = "document.replace" if replaces else "document.upload"
            details = {"title": doc.title}
            if replaces:
                details["replaces"] = str(replaces.id)
            await record(db, action, user_id, "document", doc_id, details)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            existing = await db.scalar(select(Document).where(dup_filter, Document.sha256 == received.sha256))
            if existing is not None:
                raise _duplicate(existing) from None
            if replaces is not None:
                raise AppError(
                    "replace_in_progress",
                    "A new version of this document is already being processed.",
                    status_code=409,
                    retryable=True,
                ) from None
            raise
    except BaseException:
        temp.unlink(missing_ok=True)
        if stored_key is not None:
            storage.delete(stored_key)
        raise
    # Committed: from here on the file must stay, whatever happens.
    await db.refresh(doc)
    if wake is not None:
        wake()
    return doc


def _duplicate(existing: Document) -> AppError:
    return AppError(
        "duplicate_document",
        "This file has already been uploaded here.",
        status_code=409,
        details={"document_id": str(existing.id), "status": existing.status},
    )


# ------------------------------------------------------------------------ update / delete


async def update_kb_document(
    db: AsyncSession, document_id: uuid.UUID, actor_id: uuid.UUID, changes: dict[str, Any]
) -> Document:
    doc = await get_kb_document(db, document_id, for_update=True)
    before = {k: getattr(doc, k) for k in changes}
    for key, value in changes.items():
        setattr(doc, key, value)
    if before != changes:
        await record(
            db,
            "document.update",
            actor_id,
            "document",
            doc.id,
            {"title": doc.title, "before": before, "after": changes},
        )
    await db.commit()
    await db.refresh(doc)
    return doc


async def delete_kb_document(
    db: AsyncSession, storage: Storage, document_id: uuid.UUID, actor_id: uuid.UUID
) -> None:
    """Chunks and pages cascade in the same transaction; old citations keep their snapshots (§5.3)."""
    doc = await get_kb_document(db, document_id, for_update=True)
    key, title = doc.storage_key, doc.title
    await db.delete(doc)
    await record(db, "document.delete", actor_id, "document", document_id, {"title": title})
    await db.commit()
    storage.delete(key)  # after the commit: no row ever points to a removed file


async def _forget_attachments(db: AsyncSession, documents: list[Document]) -> list[str]:
    """Wipe personal data from citations, then delete the rows (pages and chunks cascade)."""
    if not documents:
        return []
    ids = [d.id for d in documents]
    await db.execute(
        update(MessageSource)
        .where(MessageSource.document_id.in_(ids))
        .values(excerpt=None, document_title=DELETED_FILE_TITLE, heading=None)
    )
    keys = [d.storage_key for d in documents]
    await db.execute(delete(Document).where(Document.id.in_(ids)))
    return keys


async def delete_attachment(
    db: AsyncSession,
    storage: Storage,
    *,
    owner_user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    document_id: uuid.UUID,
) -> None:
    # Same lock order as the chat prepare step: the conversation first, then the document (§5.3).
    await owned_conversation(db, owner_user_id, conversation_id, for_update=True)
    doc = await get_attachment(
        db,
        owner_user_id=owner_user_id,
        conversation_id=conversation_id,
        document_id=document_id,
        for_update=True,
    )
    keys = await _forget_attachments(db, [doc])
    await db.commit()
    for key in keys:
        storage.delete(key)


async def delete_conversation_attachments(db: AsyncSession, conversation_id: uuid.UUID) -> list[str]:
    """For the chat soft delete: the caller holds the conversation lock and commits; returns file keys."""
    docs = list(
        await db.scalars(
            select(Document)
            .where(Document.kind == ATT, Document.conversation_id == conversation_id)
            .with_for_update()
        )
    )
    return await _forget_attachments(db, docs)


async def generating_in(db: AsyncSession, conversation_id: uuid.UUID) -> bool:
    return (
        await db.scalar(
            select(func.count()).where(
                Message.conversation_id == conversation_id, Message.status == "streaming"
            )
        )
    ) > 0
