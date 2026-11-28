"""User management for admins: list, promote or demote, disable or enable (v2-architecture §4.1, §11.5).

Rules:
- Env admins (ADMIN_EMAILS) can't be changed from the UI: `env_managed`.
- There is always at least one active admin: `last_admin`.
- Disabling deletes the user's sessions and cancels any reply they are generating.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record
from app.core.errors import AppError
from app.core.generations import GenerationRegistry
from app.db.models import AuthSession, Membership, User

PAGE_SIZE = 50


def _cursor_encode(created_at: datetime, user_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{user_id}".encode()).decode()


def _cursor_decode(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        ts, uid = raw.split("|", 1)
        return datetime.fromisoformat(ts), uuid.UUID(uid)
    except (ValueError, UnicodeDecodeError):
        raise AppError("validation_error", "Invalid cursor.", status_code=422) from None


async def list_users(
    db: AsyncSession, *, query: str | None, cursor: str | None, limit: int = PAGE_SIZE
) -> tuple[list[dict], str | None]:
    """Newest first. Only account data (email, role, status, dates), never conversation content."""
    last_seen = (
        select(AuthSession.user_id, func.max(AuthSession.last_seen_at).label("last_active_at"))
        .group_by(AuthSession.user_id)
        .subquery()
    )
    stmt = (
        select(User, last_seen.c.last_active_at)
        .outerjoin(last_seen, last_seen.c.user_id == User.id)
        .order_by(User.created_at.desc(), User.id.desc())
        .limit(limit + 1)
    )
    if query:
        stmt = stmt.where(User.email.ilike(f"%{query.strip()}%"))
    if cursor:
        ts, uid = _cursor_decode(cursor)
        stmt = stmt.where((User.created_at < ts) | ((User.created_at == ts) & (User.id < uid)))
    rows = (await db.execute(stmt)).unique().all()
    items = [_user_row(user, last_active) for user, last_active in rows[:limit]]
    next_cursor = (
        _cursor_encode(rows[limit - 1][0].created_at, rows[limit - 1][0].id) if len(rows) > limit else None
    )
    return items, next_cursor


def _user_row(user: User, last_active_at: datetime | None) -> dict:
    m = user.membership
    return {
        "id": user.id,
        "email": user.email,
        "role": m.role if m else "customer",
        "role_source": m.role_source if m else "signup",
        "disabled": user.disabled_at is not None,
        "created_at": user.created_at,
        "last_active_at": last_active_at,
    }


async def _active_admin_count(db: AsyncSession, *, excluding: uuid.UUID | None = None) -> int:
    stmt = (
        select(func.count())
        .select_from(Membership)
        .join(User, User.id == Membership.user_id)
        .where(Membership.role == "admin", User.disabled_at.is_(None))
    )
    if excluding is not None:
        stmt = stmt.where(Membership.user_id != excluding)
    return await db.scalar(stmt) or 0


async def update_user(
    db: AsyncSession,
    registry: GenerationRegistry,
    *,
    actor: User,
    user_id: uuid.UUID,
    role: str | None,
    disabled: bool | None,
) -> dict:
    user = await db.scalar(select(User).where(User.id == user_id).with_for_update(of=User))
    if user is None or user.membership is None:
        raise AppError("not_found", "User not found.", status_code=404)
    membership = user.membership
    changes_role = role is not None and role != membership.role
    changes_disabled = disabled is not None and disabled != (user.disabled_at is not None)
    if not changes_role and not changes_disabled:
        return _user_row(user, None)

    if membership.role_source == "env":
        raise AppError(
            "env_managed",
            "This admin is set by ADMIN_EMAILS on the server and can't be changed here.",
            status_code=409,
        )
    removes_admin = membership.role == "admin" and (
        (changes_role and role != "admin") or (changes_disabled and disabled)
    )
    if removes_admin and await _active_admin_count(db, excluding=user.id) == 0:
        raise AppError("last_admin", "There must always be at least one active admin.", status_code=409)

    cancelled = 0
    if changes_role:
        before = membership.role
        membership.role, membership.role_source = role, "admin"
        await record(db, "user.role_change", actor.id, "user", user.id, {"before": before, "after": role})
    if changes_disabled:
        if disabled:
            user.disabled_at = datetime.now(UTC)
            await db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
            await record(db, "user.disable", actor.id, "user", user.id)
        else:
            user.disabled_at = None
            await record(db, "user.enable", actor.id, "user", user.id)
    await db.commit()
    if changes_disabled and disabled:
        # After the commit: sessions are gone, so the cancelled user can't start anything new.
        cancelled = registry.cancel_user(user.id)
    row = _user_row(user, None)
    row["cancelled_generations"] = cancelled
    return row
