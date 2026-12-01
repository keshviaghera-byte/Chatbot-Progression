"""Conversation CRUD and message history (all ownership-scoped)."""

from __future__ import annotations

import uuid

import structlog
from fastapi import APIRouter, Request, status
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession, Registry, Runtime
from app.conversations import service
from app.db.models import Memory, MessageMemory, MessageSource, ToolCallRecord
from app.schemas.conversations import (
    ActionDecisionOut,
    ActionOut,
    CitationOut,
    ConversationCreate,
    ConversationOut,
    ConversationUpdate,
    MemoryChangeOut,
    MemoryRef,
    MessageOut,
    ToolStepOut,
)
from app.tools import actions
from app.tools.base import label_for
from app.tools.registry import BY_NAME

router = APIRouter(prefix="/api/conversations", tags=["conversations"])


def _bind(conversation_id: uuid.UUID) -> None:
    structlog.contextvars.bind_contextvars(conversation_id=str(conversation_id))


@router.get("", response_model=list[ConversationOut])
async def list_conversations(user: CurrentUser, db: DbSession) -> list[ConversationOut]:
    return [ConversationOut.model_validate(c) for c in await service.list_conversations(db, user.id)]


@router.post("", response_model=ConversationOut, status_code=status.HTTP_201_CREATED)
async def create_conversation(
    body: ConversationCreate,
    user: CurrentUser,
    db: DbSession,
    registry: Registry,
    runtime: Runtime,
) -> ConversationOut:
    conversation = await service.create(
        db, registry, user.id, body, None, runtime=runtime, is_admin=user.is_admin
    )
    _bind(conversation.id)
    return ConversationOut.model_validate(conversation)


@router.get("/{conversation_id}", response_model=ConversationOut)
async def get_conversation(conversation_id: uuid.UUID, user: CurrentUser, db: DbSession) -> ConversationOut:
    _bind(conversation_id)
    return ConversationOut.model_validate(await service.get_owned(db, user.id, conversation_id))


@router.patch("/{conversation_id}", response_model=ConversationOut)
async def update_conversation(
    conversation_id: uuid.UUID,
    body: ConversationUpdate,
    user: CurrentUser,
    db: DbSession,
    registry: Registry,
    runtime: Runtime,
) -> ConversationOut:
    _bind(conversation_id)
    updated = await service.update(
        db, registry, user.id, conversation_id, body, runtime=runtime, is_admin=user.is_admin
    )
    return ConversationOut.model_validate(updated)


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: uuid.UUID, request: Request, user: CurrentUser, db: DbSession
) -> None:
    _bind(conversation_id)
    await service.soft_delete(db, user.id, conversation_id, request.app.state.storage)


@router.get("/{conversation_id}/messages", response_model=list[MessageOut])
async def list_messages(conversation_id: uuid.UUID, user: CurrentUser, db: DbSession) -> list[MessageOut]:
    _bind(conversation_id)
    messages = await service.list_messages(db, user.id, conversation_id)
    replies = [m.id for m in messages if m.role == "assistant"]
    by_message = await _citations_for(db, replies)
    steps = await _tool_steps_for(db, replies)
    recalled = await _memories_for(db, user.id, replies)
    changed = await _memory_changes_for(db, user.id, messages)
    out = []
    for m in messages:
        item = MessageOut.model_validate(m)
        item.citations = by_message.get(m.id, [])
        item.tools = steps.get(m.id, [])
        item.memories = recalled.get(m.id, [])
        item.memory_changes = changed.get(m.id, [])
        out.append(item)
    return out


async def _memory_changes_for(
    db, user_id: uuid.UUID, messages: list
) -> dict[uuid.UUID, list[MemoryChangeOut]]:
    """V5: memories learned from each customer message, shown under the reply to it ("Memory updated")."""
    reply_for = {m.reply_to_id: m.id for m in messages if m.role == "assistant" and m.reply_to_id}
    if not reply_for:
        return {}
    rows = list(
        await db.scalars(
            select(Memory).where(
                Memory.user_id == user_id,
                Memory.status == "active",
                Memory.source.in_(("explicit", "extracted")),
                Memory.source_message_id.in_(list(reply_for)),
            )
        )
    )
    previous = {
        p.id: p.text
        for p in await db.scalars(
            select(Memory).where(Memory.id.in_([r.previous_id for r in rows if r.previous_id]))
        )
    }
    out: dict[uuid.UUID, list[MemoryChangeOut]] = {}
    for r in rows:
        out.setdefault(reply_for[r.source_message_id], []).append(
            MemoryChangeOut(
                id=r.id,
                text=r.text,
                change="updated" if r.previous_id else "added",
                previous_text=previous.get(r.previous_id) if r.previous_id else None,
            )
        )
    return out


async def _memories_for(
    db, user_id: uuid.UUID, message_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[MemoryRef]]:
    """V5: the memories each reply was given (still existing ones; a deleted memory disappears here too)."""
    if not message_ids:
        return {}
    rows = await db.execute(
        select(MessageMemory.message_id, Memory.id, Memory.text)
        .join(Memory, Memory.id == MessageMemory.memory_id)
        .where(MessageMemory.message_id.in_(message_ids), Memory.user_id == user_id)
        .order_by(Memory.kind, Memory.created_at)
    )
    out: dict[uuid.UUID, list[MemoryRef]] = {}
    for message_id, memory_id, text in rows:
        out.setdefault(message_id, []).append(MemoryRef(id=memory_id, text=text))
    return out


async def _tool_steps_for(db, message_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[ToolStepOut]]:
    """V4: the tool steps of each reply, in order (one query for the whole history)."""
    if not message_ids:
        return {}
    rows = await db.scalars(
        select(ToolCallRecord)
        .where(ToolCallRecord.message_id.in_(message_ids))
        .order_by(ToolCallRecord.step, ToolCallRecord.position)
    )
    out: dict[uuid.UUID, list[ToolStepOut]] = {}
    for r in rows:
        out.setdefault(r.message_id, []).append(_step_out(r))
    return out


def _step_out(r: ToolCallRecord) -> ToolStepOut:
    return ToolStepOut(
        step=r.step,
        name=r.tool,
        label=label_for(BY_NAME, r.tool, r.arguments),
        status=actions.shown_status(r),
        action=_action_out(r),
    )


def _action_out(r: ToolCallRecord) -> ActionOut | None:
    """The confirmation card of a draft/action step (rebuilt from the stored, validated arguments)."""
    tool = BY_NAME.get(r.tool)
    if (
        tool is None
        or tool.effect == "read"
        or r.status not in ("awaiting_confirmation", "confirmed", "rejected")
    ):
        return None
    try:
        summary = tool.summary(tool.Input.model_validate(r.arguments))
    except ValueError:
        summary = []
    outcome = None
    if r.status == "confirmed" and isinstance(r.result, dict) and r.result.get("ticket"):
        outcome = f"Ticket {r.result['ticket']}"
    return ActionOut(id=r.id, summary=summary, expires_at=r.expires_at, outcome=outcome)


@router.post("/{conversation_id}/actions/{action_id}/confirm", response_model=ActionDecisionOut)
async def confirm_action(
    conversation_id: uuid.UUID, action_id: uuid.UUID, user: CurrentUser, db: DbSession, runtime: Runtime
) -> ActionDecisionOut:
    """V4 step 5: the customer's Confirm on a card. Runs the action at most once (app/tools/actions.py)."""
    _bind(conversation_id)
    rec, reply = await actions.confirm(db, user, conversation_id, action_id, runtime)
    return ActionDecisionOut(step=_step_out(rec), message=MessageOut.model_validate(reply) if reply else None)


@router.post("/{conversation_id}/actions/{action_id}/reject", response_model=ActionDecisionOut)
async def reject_action(
    conversation_id: uuid.UUID, action_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> ActionDecisionOut:
    _bind(conversation_id)
    rec = await actions.reject(db, user, conversation_id, action_id)
    return ActionDecisionOut(step=_step_out(rec))


def _citation_status(src: MessageSource) -> str:
    if src.document_id is None:
        return "file_deleted" if src.kind == "attachment" else "document_removed"
    if src.kind == "knowledge_base" and src.chunk_id is None:
        return "document_updated"  # re-indexed or replaced since: the excerpt is what the answer used
    return "available"


async def _citations_for(db, message_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[CitationOut]]:
    """Cited sources only, loaded in one query for the whole history (§10.6)."""
    if not message_ids:
        return {}
    rows = await db.scalars(
        select(MessageSource).where(MessageSource.message_id.in_(message_ids), MessageSource.cited.is_(True))
    )
    out: dict[uuid.UUID, list[CitationOut]] = {}
    for src in sorted(rows, key=lambda s: int(s.label[1:])):
        out.setdefault(src.message_id, []).append(
            CitationOut(
                label=src.label,
                kind=src.kind,
                title=src.document_title,
                page_start=src.page_start,
                page_end=src.page_end,
                heading=src.heading,
                excerpt=src.excerpt,
                status=_citation_status(src),
            )
        )
    return out
