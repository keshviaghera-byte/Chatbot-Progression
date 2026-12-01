"""Admin -> Memory (V5 step 5, owner decision 5): settings live in the runtime settings; this module gives
numbers only, never what a customer's memories say, and lets an admin delete one account's memories on
request (audited)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select

from app.admin.audit import record
from app.api.deps import AdminUser, DbSession
from app.core.errors import AppError
from app.db.models import Memory, MemoryExtraction, User
from app.memory import service

router = APIRouter()
STATS_DAYS = 7


class AccountIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)


async def _user(db, email: str) -> User:
    user = await db.scalar(select(User).where(User.email == email.strip()))
    if user is None:
        raise AppError("not_found", "No account with this email.", status_code=404)
    return user


@router.get("/memory/stats")
async def memory_stats(_: AdminUser, db: DbSession) -> dict[str, Any]:
    state = case(
        (User.memory_enabled.is_(True), "on"),
        (User.memory_enabled.is_(False), "off"),
        else_="undecided",
    ).label("state")
    consent = dict((await db.execute(select(state, func.count()).group_by(state))).all())
    by_kind = dict(
        (
            await db.execute(
                select(Memory.kind, func.count()).where(Memory.status == "active").group_by(Memory.kind)
            )
        ).all()
    )
    superseded = await db.scalar(
        select(func.count()).select_from(Memory).where(Memory.status == "superseded")
    )
    with_memories = await db.scalar(
        select(func.count(func.distinct(Memory.user_id))).where(Memory.status == "active")
    )
    since = datetime.now(UTC) - timedelta(days=STATS_DAYS)
    runs = list(await db.scalars(select(MemoryExtraction).where(MemoryExtraction.created_at >= since)))
    dropped: dict[str, int] = {}
    for r in runs:
        for reason, n in (r.dropped or {}).items():
            dropped[reason] = dropped.get(reason, 0) + int(n)
    return {
        "customers": {
            "on": consent.get("on", 0),
            "off": consent.get("off", 0),
            "undecided": consent.get("undecided", 0),
        },
        "customers_with_memories": with_memories or 0,
        "memories": {k: by_kind.get(k, 0) for k in ("preference", "profile", "context")},
        "kept_for_undo": superseded or 0,
        "extractions": {
            "days": STATS_DAYS,
            "runs": len(runs),
            "explicit": sum(1 for r in runs if r.trigger == "explicit"),
            "failed": sum(1 for r in runs if r.status == "failed"),
            "proposed": sum(r.proposed for r in runs),
            "stored": sum(r.stored for r in runs),
            "tokens": sum(r.tokens or 0 for r in runs),
            "dropped": dict(sorted(dropped.items(), key=lambda kv: -kv[1])),
        },
    }


@router.get("/memory/account")
async def memory_account(
    _: AdminUser, db: DbSession, email: Annotated[str, Query(min_length=3, max_length=320)]
) -> dict[str, Any]:
    """How many memories an account has (never what they say)."""
    user = await _user(db, email)
    return {
        "email": user.email,
        "enabled": user.memory_enabled,
        "memories": await service.active_count(db, user.id),
    }


@router.post("/memory/account/delete")
async def delete_account_memory(body: AccountIn, admin: AdminUser, db: DbSession) -> dict[str, Any]:
    """Delete everything remembered about one account (e.g. on the customer's request). Audited."""
    user = await _user(db, body.email)
    deleted = await service.remove_all(db, user.id)
    await record(db, "memory.delete_account", admin.id, "user", user.id, details={"deleted": deleted})
    await db.commit()
    return {"email": user.email, "deleted": deleted}
