"""Customer memory: storage, the customer's own controls, and relevance retrieval (docs/v5-plan.md).

Every function takes the owner's `user_id` from the session and filters on it in the query: another
customer's memory is "not found", never "forbidden" (V1 rule).

Lifecycle of one memory:
- created `active` (manual, explicit or extracted); a keyed one replaces the active memory with the same
  key, which becomes `superseded` (`previous_id` points back to it);
- `superseded` rows are never used, can be restored by Undo, and are deleted after SUPERSEDED_DAYS;
- `context` memories expire (`expires_at`) and are then deleted;
- deleting a memory deletes its older versions too, and its links to replies (cascade).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.ids import DEFAULT_ORG_ID
from app.admin.runtime import RuntimeSettings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.db.models import Conversation, Memory, User
from app.memory import rules

log = get_logger(__name__)

SUPERSEDED_DAYS = 30


def _not_found() -> AppError:
    return AppError("not_found", "Memory not found.", status_code=404)


def _now() -> datetime:
    return datetime.now(UTC)


async def purge(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Delete this user's expired context memories and old superseded versions (lazy, on access)."""
    now = _now()
    await db.execute(
        delete(Memory).where(
            Memory.user_id == user_id,
            or_(
                Memory.expires_at <= now,
                (Memory.status == "superseded")
                & (Memory.superseded_at <= now - timedelta(days=SUPERSEDED_DAYS)),
            ),
        )
    )


async def get_owned(
    db: AsyncSession, user_id: uuid.UUID, memory_id: uuid.UUID, *, lock: bool = False
) -> Memory:
    stmt = select(Memory).where(Memory.id == memory_id, Memory.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update()
    memory = await db.scalar(stmt)
    if memory is None:
        raise _not_found()
    return memory


async def list_memories(db: AsyncSession, user_id: uuid.UUID) -> list[Memory]:
    """Active memories, and the superseded ones still kept for Undo."""
    await purge(db, user_id)
    rows = await db.scalars(
        select(Memory).where(Memory.user_id == user_id).order_by(Memory.kind, Memory.created_at.desc())
    )
    return list(rows)


async def active_count(db: AsyncSession, user_id: uuid.UUID) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(Memory)
            .where(Memory.user_id == user_id, Memory.status == "active")
        )
        or 0
    )


class Refused(AppError):
    """A memory that may not be stored; `reason` is one of the rules' reasons (kept for statistics)."""

    def __init__(self, reason: str) -> None:
        messages = {
            "unknown_kind": "That kind of memory isn't supported.",
            "unknown_key": "That kind of memory isn't supported.",
            "empty": "Write what the assistant should remember.",
            "too_long": f"Keep it under {rules.MAX_TEXT} characters.",
            "duplicate": "The assistant already remembers this.",
            "limit": "You have reached the number of memories that can be kept. Delete some first.",
        }
        super().__init__(
            "memory_refused",
            messages.get(
                reason,
                "This can't be remembered: payment details, passwords, ID numbers, addresses, contact "
                "details, health, beliefs and other people's details are never stored.",
            ),
            status_code=422,
            details={"reason": reason},
        )
        self.reason = reason


async def add(
    db: AsyncSession,
    user_id: uuid.UUID,
    runtime: RuntimeSettings,
    *,
    kind: str,
    key: str | None,
    text: str,
    source: str,
    conversation_id: uuid.UUID | None = None,
    message_id: uuid.UUID | None = None,
    quote: str | None = None,
    replaces: Memory | None = None,
) -> Memory:
    """Store one memory after every check (raises Refused). `replaces` (or an active memory with the same
    key) becomes superseded. The caller commits."""
    text = " ".join((text or "").split())
    if reason := rules.check(kind, key, text):
        raise Refused(reason)
    if reason := rules.sensitive_reason(text):
        raise Refused(reason)
    # The quote is checked too (decision #83: the probe saw a card number inside a quote). Contact details
    # are the one exception: the stored quote is masked, and "I live in Pune, call me on …" stays useful.
    quote_reason = rules.sensitive_reason(quote or "")
    if quote_reason and quote_reason != "contact_details":
        raise Refused(quote_reason)
    await purge(db, user_id)
    actives = list(
        await db.scalars(
            select(Memory).where(Memory.user_id == user_id, Memory.status == "active").with_for_update()
        )
    )
    if replaces is None and key is not None:
        replaces = next((m for m in actives if m.key == key), None)
    if any(rules.normalise(m.text) == rules.normalise(text) and m is not replaces for m in actives):
        raise Refused("duplicate")
    if replaces is None and len(actives) >= runtime.memory_max_per_user:
        raise Refused("limit")
    now = _now()
    if replaces is not None:
        replaces.status, replaces.superseded_at = "superseded", now
        await db.flush()  # free the "one active per key" slot before inserting
    memory = Memory(
        organization_id=DEFAULT_ORG_ID,
        user_id=user_id,
        kind=kind,
        key=key,
        text=text,
        status="active",
        previous_id=replaces.id if replaces is not None else None,
        source=source,
        source_conversation_id=conversation_id,
        source_message_id=message_id,
        source_quote=rules.mask_quote(quote),
        expires_at=now + timedelta(days=runtime.memory_context_days) if kind == "context" else None,
    )
    db.add(memory)
    await db.flush()
    return memory


async def edit(db: AsyncSession, user_id: uuid.UUID, memory_id: uuid.UUID, text: str) -> Memory:
    memory = await get_owned(db, user_id, memory_id, lock=True)
    if memory.status != "active":
        raise AppError("memory_not_active", "Only current memories can be edited.", status_code=409)
    text = " ".join((text or "").split())
    if reason := rules.check(memory.kind, memory.key, text) or rules.sensitive_reason(text):
        raise Refused(reason)
    memory.text, memory.source = text, "edited"
    memory.embedding = memory.embedding_model = None  # re-embedded when next needed
    await db.flush()
    return memory


async def _chain(db: AsyncSession, memory: Memory) -> list[uuid.UUID]:
    """This memory and all its older versions."""
    ids, current = [memory.id], memory.previous_id
    while current is not None and current not in ids and len(ids) < 50:
        ids.append(current)
        current = await db.scalar(select(Memory.previous_id).where(Memory.id == current))
    return ids


async def remove(db: AsyncSession, user_id: uuid.UUID, memory_id: uuid.UUID) -> None:
    memory = await get_owned(db, user_id, memory_id, lock=True)
    await db.execute(delete(Memory).where(Memory.user_id == user_id, Memory.id.in_(await _chain(db, memory))))


async def remove_all(db: AsyncSession, user_id: uuid.UUID) -> int:
    result = await db.execute(delete(Memory).where(Memory.user_id == user_id))
    return result.rowcount or 0


async def undo(db: AsyncSession, user_id: uuid.UUID, memory_id: uuid.UUID) -> Memory | None:
    """Undo a change: a new memory is deleted (its earlier version, if any, comes back); a superseded
    ("forgotten") memory comes back. Returns the memory that is now active, if any."""
    memory = await get_owned(db, user_id, memory_id, lock=True)
    if memory.status == "active":
        previous = (
            await db.scalar(
                select(Memory)
                .where(Memory.id == memory.previous_id, Memory.user_id == user_id)
                .with_for_update()
            )
            if memory.previous_id
            else None
        )
        await db.delete(memory)
        await db.flush()
        if previous is not None and previous.status == "superseded":
            previous.status, previous.superseded_at = "active", None
            await db.flush()
            return previous
        return None
    if memory.key is not None:
        clash = await db.scalar(
            select(Memory.id).where(
                Memory.user_id == user_id, Memory.key == memory.key, Memory.status == "active"
            )
        )
        if clash is not None:
            raise AppError(
                "memory_conflict", "A newer memory replaces this one; delete it first.", status_code=409
            )
    memory.status, memory.superseded_at = "active", None
    await db.flush()
    return memory


async def forget(db: AsyncSession, memory: Memory) -> None:
    """Stop using a memory but keep it for Undo (an extraction's "forget")."""
    memory.status, memory.superseded_at = "superseded", _now()
    await db.flush()


async def set_consent(db: AsyncSession, user: User, enabled: bool) -> None:
    user.memory_enabled, user.memory_decided_at = enabled, _now()
    await db.flush()


async def provenance(db: AsyncSession, memories: list[Memory]) -> dict[uuid.UUID, dict[str, Any]]:
    """Where each memory came from: the chat's title, or that the chat was deleted."""
    ids = {m.source_conversation_id for m in memories if m.source_conversation_id}
    chats = (
        {c.id: c for c in await db.scalars(select(Conversation).where(Conversation.id.in_(ids)))}
        if ids
        else {}
    )
    out = {}
    for m in memories:
        chat = chats.get(m.source_conversation_id) if m.source_conversation_id else None
        out[m.id] = {
            "conversation_id": str(chat.id) if chat and chat.deleted_at is None else None,
            "conversation_title": chat.title if chat and chat.deleted_at is None else None,
            "conversation_deleted": bool(m.source_conversation_id and (chat is None or chat.deleted_at)),
            "quote": m.source_quote,
        }
    return out


def export_rows(memories: list[Memory], where: dict[uuid.UUID, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "text": m.text,
            "kind": m.kind,
            "key": m.key,
            "status": m.status,
            "source": m.source,
            "created_at": m.created_at.isoformat() if m.created_at else None,
            "updated_at": m.updated_at.isoformat() if m.updated_at else None,
            "expires_at": m.expires_at.isoformat() if m.expires_at else None,
            "from_chat": where[m.id]["conversation_title"],
            "quote": m.source_quote,
        }
        for m in memories
    ]


# ------------------------------------------------------------------ embeddings and retrieval


async def ensure_embeddings(db: AsyncSession, embedder: Any, memories: list[Memory]) -> None:
    """(Re)compute missing embeddings, or ones from another embedding model (after an Admin switch)."""
    stale = [m for m in memories if m.embedding is None or m.embedding_model != embedder.name]
    if not stale:
        return
    vectors = await anyio.to_thread.run_sync(embedder.embed_documents, [m.text for m in stale])
    for m, vec in zip(stale, vectors, strict=True):
        m.embedding, m.embedding_model = vec, embedder.name
    await db.flush()


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


async def retrieve(
    db: AsyncSession,
    embedder: Any,
    user_id: uuid.UUID,
    query_vec: list[float],
    runtime: RuntimeSettings,
) -> list[tuple[Memory, float | None]]:
    """The memories to give the model for this message: always-on preferences, then the most relevant
    others above the threshold (top-k). A user has at most a few hundred memories, so an exact scan over
    their own rows is used (no ANN index, no cross-user filtering problem). Score None = always-on."""
    await purge(db, user_id)
    memories = list(
        await db.scalars(select(Memory).where(Memory.user_id == user_id, Memory.status == "active"))
    )
    if not memories:
        return []
    await ensure_embeddings(db, embedder, memories)
    always = [m for m in memories if m.key in rules.ALWAYS_ON_KEYS]
    scored = sorted(
        ((m, _cosine(query_vec, list(m.embedding))) for m in memories if m not in always),
        key=lambda pair: pair[1],
        reverse=True,
    )
    relevant = [(m, round(s, 4)) for m, s in scored if s >= runtime.memory_min_score][: runtime.memory_top_k]
    return [(m, None) for m in always] + relevant
