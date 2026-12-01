"""V5: the customer's own memory (docs/v5-plan.md §E-F). Everything is scoped to the signed-in user."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import CurrentUser, DbSession, Runtime
from app.core.errors import AppError
from app.db.models import Memory
from app.memory import service

router = APIRouter(prefix="/api/memory", tags=["memory"])


class Provenance(BaseModel):
    conversation_id: str | None
    conversation_title: str | None
    conversation_deleted: bool
    quote: str | None


class MemoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    key: str | None
    text: str
    status: str
    source: str
    previous_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    last_used_at: datetime | None
    use_count: int
    expires_at: datetime | None
    superseded_at: datetime | None
    provenance: Provenance | None = None


class MemoryList(BaseModel):
    available: bool  # the admin switched memory on
    enabled: bool | None  # the customer's choice; None = not asked yet
    items: list[MemoryOut]


class ConsentIn(BaseModel):
    enabled: bool


class MemoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["preference", "profile", "context"]
    text: Annotated[str, Field(min_length=1, max_length=200)]


class MemoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(min_length=1, max_length=200)]


async def _out(db, memories: list[Memory]) -> list[MemoryOut]:
    where = await service.provenance(db, memories)
    out = []
    for m in memories:
        item = MemoryOut.model_validate(m)
        item.provenance = Provenance(**where[m.id])
        out.append(item)
    return out


@router.get("", response_model=MemoryList)
async def list_memory(user: CurrentUser, db: DbSession, runtime: Runtime) -> MemoryList:
    memories = await service.list_memories(db, user.id)
    await db.commit()
    return MemoryList(
        available=runtime.memory_enabled, enabled=user.memory_enabled, items=await _out(db, memories)
    )


@router.put("/settings", response_model=MemoryList)
async def set_memory_consent(
    body: ConsentIn, user: CurrentUser, db: DbSession, runtime: Runtime
) -> MemoryList:
    """Turn memory on or off for yourself (off keeps what is stored, unused; delete it separately)."""
    await service.set_consent(db, user, body.enabled)
    await db.commit()
    return await list_memory(user, db, runtime)


@router.post("", response_model=MemoryOut, status_code=status.HTTP_201_CREATED)
async def add_memory(body: MemoryIn, user: CurrentUser, db: DbSession, runtime: Runtime) -> MemoryOut:
    """A memory the customer writes themselves, with the same checks as extracted ones."""
    if not runtime.memory_enabled or not user.memory_enabled:
        raise AppError("memory_off", "Turn memory on first.", status_code=409)
    memory = await service.add(
        db, user.id, runtime, kind=body.kind, key=None, text=body.text, source="manual"
    )
    await db.commit()
    await db.refresh(memory)
    return (await _out(db, [memory]))[0]


@router.patch("/{memory_id}", response_model=MemoryOut)
async def edit_memory(memory_id: uuid.UUID, body: MemoryPatch, user: CurrentUser, db: DbSession) -> MemoryOut:
    memory = await service.edit(db, user.id, memory_id, body.text)
    await db.commit()
    await db.refresh(memory)
    return (await _out(db, [memory]))[0]


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(memory_id: uuid.UUID, user: CurrentUser, db: DbSession) -> None:
    await service.remove(db, user.id, memory_id)
    await db.commit()


@router.delete("")
async def delete_all_memory(user: CurrentUser, db: DbSession) -> dict[str, int]:
    deleted = await service.remove_all(db, user.id)
    await db.commit()
    return {"deleted": deleted}


@router.post("/{memory_id}/undo")
async def undo_memory(memory_id: uuid.UUID, user: CurrentUser, db: DbSession) -> dict[str, Any]:
    """Undo "Memory updated": a new memory goes away (its earlier value returns); a forgotten one returns."""
    restored = await service.undo(db, user.id, memory_id)
    await db.commit()
    if restored is not None:
        await db.refresh(restored)
    return {"restored": (await _out(db, [restored]))[0].model_dump(mode="json") if restored else None}


@router.get("/export")
async def export_memory(request: Request, user: CurrentUser, db: DbSession) -> JSONResponse:
    memories = await service.list_memories(db, user.id)
    rows = service.export_rows(memories, await service.provenance(db, memories))
    return JSONResponse(
        {"memories": rows}, headers={"Content-Disposition": 'attachment; filename="my-memories.json"'}
    )
