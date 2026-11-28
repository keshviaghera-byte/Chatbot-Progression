"""Company knowledge base for admins (docs/v2-architecture.md §5.4, §11.1–11.3).

Every lookup goes through `get_kb_document`, which only returns company documents: an admin using a
customer file's ID gets 404 (O3, S1).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy import func, select

from app.admin.audit import record
from app.api.deps import AdminUser, AppSettings, DbSession
from app.api.files import download_response, storage_of, wake_ingestion
from app.core.errors import AppError
from app.db.models import Document, DocumentChunk, DocumentPage, User
from app.documents import service
from app.documents.upload import receive_upload
from app.ingestion.runner import requeue
from app.schemas.documents import (
    KnowledgeDocumentList,
    KnowledgeDocumentOut,
    KnowledgeDocumentPatch,
    PagedChunks,
    PagedPages,
)

router = APIRouter(prefix="/documents")


async def _upload_guard(request: Request, admin: AdminUser, db: DbSession, settings: AppSettings) -> User:
    """Runs before the body is read: role, rate limit, free space, quota pre-check (§6.1)."""
    request.app.state.upload_limiter_admin.check(f"upload:{admin.id}", "Too many uploads. Please wait.")
    storage_of(request).check_free_space()
    await service.precheck_quota(db, settings, kind=service.KB, user_id=admin.id, conversation_id=None)
    return admin


UploadAdmin = Annotated[User, Depends(_upload_guard)]


def _out(doc: Document, request: Request) -> KnowledgeDocumentOut:
    out = KnowledgeDocumentOut.model_validate(doc)
    checker = getattr(request.app.state, "is_outdated", None)
    out.outdated = bool(checker and checker(doc))
    return out


@router.post("", response_model=KnowledgeDocumentOut, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    request: Request, admin: UploadAdmin, db: DbSession, settings: AppSettings
) -> KnowledgeDocumentOut:
    storage = storage_of(request)
    limits = service.limits_for(service.KB, settings)
    received = await receive_upload(request, storage.new_temp(), limit_bytes=limits.max_file_bytes)
    category = (received.fields.get("category") or "").strip()[:64] or None
    doc = await service.create_document(
        db,
        settings,
        storage,
        received,
        kind=service.KB,
        user_id=admin.id,
        category=category,
        wake=lambda: wake_ingestion(request),
    )
    return _out(doc, request)


@router.get("", response_model=KnowledgeDocumentList)
async def list_documents(
    request: Request,
    _: AdminUser,
    db: DbSession,
    status_filter: Annotated[str | None, Query(alias="status", max_length=16)] = None,
    category: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> KnowledgeDocumentList:
    stmt = select(Document).where(Document.kind == service.KB).order_by(Document.updated_at.desc())
    if status_filter:
        stmt = stmt.where(Document.status == status_filter)
    if category:
        stmt = stmt.where(Document.category == category)
    if q:
        stmt = stmt.where(Document.title.ilike(f"%{q.strip()}%"))
    return KnowledgeDocumentList(items=[_out(d, request) for d in await db.scalars(stmt.limit(1000))])


@router.get("/{document_id}", response_model=KnowledgeDocumentOut)
async def get_document(
    document_id: uuid.UUID, request: Request, _: AdminUser, db: DbSession
) -> KnowledgeDocumentOut:
    return _out(await service.get_kb_document(db, document_id), request)


@router.patch("/{document_id}", response_model=KnowledgeDocumentOut)
async def update_document(
    document_id: uuid.UUID, body: KnowledgeDocumentPatch, request: Request, admin: AdminUser, db: DbSession
) -> KnowledgeDocumentOut:
    changes = body.model_dump(exclude_unset=True)
    if "title" in changes and not changes["title"]:
        changes.pop("title")
    if "category" in changes:
        changes["category"] = changes["category"] or None
    doc = await service.update_kb_document(db, document_id, admin.id, changes)
    return _out(doc, request)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID, request: Request, admin: AdminUser, db: DbSession
) -> Response:
    await service.delete_kb_document(db, storage_of(request), document_id, admin.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{document_id}/file")
async def download_document(document_id: uuid.UUID, request: Request, _: AdminUser, db: DbSession):
    doc = await service.get_kb_document(db, document_id)
    return download_response(storage_of(request), doc.storage_key, doc.filename, doc.media_type)


@router.get("/{document_id}/pages", response_model=PagedPages)
async def document_pages(
    document_id: uuid.UUID,
    _: AdminUser,
    db: DbSession,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PagedPages:
    await service.get_kb_document(db, document_id)
    total = await db.scalar(select(func.count()).where(DocumentPage.document_id == document_id))
    rows = await db.scalars(
        select(DocumentPage)
        .where(DocumentPage.document_id == document_id)
        .order_by(func.coalesce(DocumentPage.page_no, 0))
        .offset(offset)
        .limit(limit)
    )
    return PagedPages(items=list(rows), total=total or 0)


@router.get("/{document_id}/chunks", response_model=PagedChunks)
async def document_chunks(
    document_id: uuid.UUID,
    _: AdminUser,
    db: DbSession,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PagedChunks:
    await service.get_kb_document(db, document_id)
    total = await db.scalar(select(func.count()).where(DocumentChunk.document_id == document_id))
    rows = await db.scalars(
        select(DocumentChunk)
        .where(DocumentChunk.document_id == document_id)
        .order_by(DocumentChunk.embedding_model, DocumentChunk.ordinal)
        .offset(offset)
        .limit(limit)
    )
    return PagedChunks(items=list(rows), total=total or 0)


def _runner(request: Request):
    return request.app.state.runner


@router.post("/reindex-outdated")
async def reindex_outdated(request: Request, admin: AdminUser, db: DbSession) -> dict[str, int]:
    """Queue every document (company and customer) whose index settings are out of date (§7.3)."""
    runner = _runner(request)
    queued = 0
    rows = await db.scalars(
        select(Document).where(Document.status.in_(("indexed", "failed"))).with_for_update(skip_locked=True)
    )
    for doc in rows:
        if runner.is_outdated(doc):  # indexed with settings that differ from the current ones
            await requeue(db, doc)
            queued += 1
    await record(db, "documents.reindex_outdated", admin.id, "documents", None, {"queued": queued})
    await db.commit()
    wake_ingestion(request)
    return {"queued": queued}


@router.post(
    "/{document_id}/reindex", response_model=KnowledgeDocumentOut, status_code=status.HTTP_202_ACCEPTED
)
async def reindex_document(
    document_id: uuid.UUID, request: Request, admin: AdminUser, db: DbSession
) -> KnowledgeDocumentOut:
    doc = await service.get_kb_document(db, document_id, for_update=True)
    if doc.status in ("queued", "processing"):
        raise AppError(
            "already_processing", "This document is already being processed.", status_code=409, retryable=True
        )
    await requeue(db, doc)
    await record(db, "document.reindex", admin.id, "document", doc.id, {"title": doc.title})
    await db.commit()
    await db.refresh(doc)
    wake_ingestion(request)
    return _out(doc, request)


@router.post(
    "/{document_id}/replace", response_model=KnowledgeDocumentOut, status_code=status.HTTP_202_ACCEPTED
)
async def replace_document(
    document_id: uuid.UUID, request: Request, admin: UploadAdmin, db: DbSession, settings: AppSettings
) -> KnowledgeDocumentOut:
    """Upload a new version. The old one keeps answering until the new one is indexed, then both are
    swapped in one transaction; a failed new version leaves the old one untouched (§11.2)."""
    old = await service.get_kb_document(db, document_id)
    storage = storage_of(request)
    limits = service.limits_for(service.KB, settings)
    received = await receive_upload(request, storage.new_temp(), limit_bytes=limits.max_file_bytes)
    doc = await service.create_document(
        db,
        settings,
        storage,
        received,
        kind=service.KB,
        user_id=admin.id,
        replaces=old,
        wake=lambda: wake_ingestion(request),
    )
    return _out(doc, request)
