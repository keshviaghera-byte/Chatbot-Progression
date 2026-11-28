"""Audit log, read-only (docs/v2-architecture.md §11.8)."""

from __future__ import annotations

import base64
import uuid
from datetime import datetime

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.api.deps import AdminUser, DbSession
from app.core.errors import AppError
from app.db.models import AuditEvent, User
from app.schemas.admin import AuditEventOut, AuditList

router = APIRouter()


def _encode(ts: datetime, eid: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{ts.isoformat()}|{eid}".encode()).decode()


def _decode(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        ts, eid = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        return datetime.fromisoformat(ts), uuid.UUID(eid)
    except (ValueError, UnicodeDecodeError):
        raise AppError("validation_error", "Invalid cursor.", status_code=422) from None


@router.get("/audit", response_model=AuditList)
async def list_audit(
    _: AdminUser,
    db: DbSession,
    action: str | None = Query(default=None, max_length=64),
    cursor: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
) -> AuditList:
    stmt = (
        select(AuditEvent, User.email)
        .outerjoin(User, User.id == AuditEvent.actor_user_id)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit + 1)
    )
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    if cursor:
        ts, eid = _decode(cursor)
        stmt = stmt.where(
            (AuditEvent.created_at < ts) | ((AuditEvent.created_at == ts) & (AuditEvent.id < eid))
        )
    rows = (await db.execute(stmt)).all()
    items = []
    for event, email in rows[:limit]:
        out = AuditEventOut.model_validate(event)
        out.actor_email = email
        items.append(out)
    next_cursor = _encode(rows[limit - 1][0].created_at, rows[limit - 1][0].id) if len(rows) > limit else None
    return AuditList(items=items, next_cursor=next_cursor)
