"""Customer files attached to a chat, and "My files" (docs/v2-architecture.md §5.4, §12).

A file belongs to one owner and one conversation; every lookup checks both (404 otherwise).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select

from app.api.deps import AppSettings, CurrentUser, DbSession
from app.api.files import storage_of, wake_ingestion
from app.core.errors import AppError
from app.db.models import Conversation, Document, User
from app.documents import service
from app.documents.upload import receive_upload
from app.ingestion.runner import requeue
from app.schemas.documents import AttachmentOut, MyFileOut

router = APIRouter(tags=["attachments"])


async def _upload_guard(
    conversation_id: uuid.UUID, request: Request, user: CurrentUser, db: DbSession, settings: AppSettings
) -> User:
    """Runs before the body is read: ownership, rate limit, free space, quota pre-check (§6.1)."""
    await service.owned_conversation(db, user.id, conversation_id)
    request.app.state.upload_limiter_customer.check(f"upload:{user.id}", "Too many uploads. Please wait.")
    storage_of(request).check_free_space()
    await service.precheck_quota(
        db, settings, kind=service.ATT, user_id=user.id, conversation_id=conversation_id
    )
    return user


UploadUser = Annotated[User, Depends(_upload_guard)]


@router.post(
    "/api/conversations/{conversation_id}/attachments",
    response_model=AttachmentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_attachment(
    conversation_id: uuid.UUID, request: Request, user: UploadUser, db: DbSession, settings: AppSettings
) -> AttachmentOut:
    storage = storage_of(request)
    limits = service.limits_for(service.ATT, settings)
    received = await receive_upload(request, storage.new_temp(), limit_bytes=limits.max_file_bytes)
    doc = await service.create_document(
        db,
        settings,
        storage,
        received,
        kind=service.ATT,
        user_id=user.id,
        conversation_id=conversation_id,
        wake=lambda: wake_ingestion(request),
    )
    return AttachmentOut.model_validate(doc)


@router.get("/api/conversations/{conversation_id}/attachments", response_model=list[AttachmentOut])
async def list_attachments(
    conversation_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> list[AttachmentOut]:
    await service.owned_conversation(db, user.id, conversation_id)
    rows = await db.scalars(
        select(Document)
        .where(
            Document.kind == service.ATT,
            Document.owner_user_id == user.id,
            Document.conversation_id == conversation_id,
        )
        .order_by(Document.created_at)
    )
    return [AttachmentOut.model_validate(d) for d in rows]


@router.delete(
    "/api/conversations/{conversation_id}/attachments/{document_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_attachment(
    conversation_id: uuid.UUID, document_id: uuid.UUID, request: Request, user: CurrentUser, db: DbSession
) -> Response:
    await service.delete_attachment(
        db,
        storage_of(request),
        owner_user_id=user.id,
        conversation_id=conversation_id,
        document_id=document_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/api/attachments", response_model=list[MyFileOut])
async def my_files(user: CurrentUser, db: DbSession) -> list[MyFileOut]:
    """Every file of the caller, across chats (O2: still usable only in its own chat)."""
    rows = await db.execute(
        select(Document, Conversation.title)
        .join(Conversation, Conversation.id == Document.conversation_id)
        .where(
            Document.kind == service.ATT,
            Document.owner_user_id == user.id,
            Conversation.deleted_at.is_(None),
        )
        .order_by(Document.created_at.desc())
    )
    out = []
    for doc, title in rows:
        item = MyFileOut.model_validate(
            {**AttachmentOut.model_validate(doc).model_dump(), "conversation_title": title}
        )
        out.append(item)
    return out


@router.post(
    "/api/conversations/{conversation_id}/attachments/{document_id}/retry",
    response_model=AttachmentOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_attachment(
    conversation_id: uuid.UUID, document_id: uuid.UUID, request: Request, user: CurrentUser, db: DbSession
) -> AttachmentOut:
    """Process a failed file again (§7.4)."""
    await service.owned_conversation(db, user.id, conversation_id)
    doc = await service.get_attachment(
        db, owner_user_id=user.id, conversation_id=conversation_id, document_id=document_id, for_update=True
    )
    if doc.status in ("queued", "processing"):
        raise AppError(
            "already_processing", "This file is already being processed.", status_code=409, retryable=True
        )
    if doc.status != "failed":
        raise AppError("not_retryable", "Only files that failed can be retried.", status_code=409)
    await requeue(db, doc, job_kind="index")
    await db.commit()
    await db.refresh(doc)
    wake_ingestion(request)
    return AttachmentOut.model_validate(doc)
