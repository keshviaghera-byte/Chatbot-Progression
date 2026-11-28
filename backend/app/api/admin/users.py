"""User management (docs/v2-architecture.md §11.5)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query

from app.admin import users as service
from app.api.deps import AdminUser, DbSession, Generations
from app.schemas.admin import AdminUserList, AdminUserOut, AdminUserPatch

router = APIRouter()


@router.get("/users", response_model=AdminUserList)
async def list_users(
    _: AdminUser,
    db: DbSession,
    query: str | None = Query(default=None, max_length=254),
    cursor: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=service.PAGE_SIZE, ge=1, le=200),
) -> AdminUserList:
    items, next_cursor = await service.list_users(db, query=query, cursor=cursor, limit=limit)
    return AdminUserList(items=[AdminUserOut(**i) for i in items], next_cursor=next_cursor)


@router.patch("/users/{user_id}", response_model=AdminUserOut)
async def update_user(
    user_id: uuid.UUID, body: AdminUserPatch, admin: AdminUser, db: DbSession, generations: Generations
) -> AdminUserOut:
    row = await service.update_user(
        db, generations, actor=admin, user_id=user_id, role=body.role, disabled=body.disabled
    )
    row.pop("cancelled_generations", None)
    return AdminUserOut(**row)
