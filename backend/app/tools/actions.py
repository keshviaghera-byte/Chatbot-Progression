"""V4 step 5: the customer confirms or cancels an action the assistant prepared (docs/v4-plan.md §D).

Only these functions run a draft/action tool, and only for the signed-in owner of the conversation:
- the conversation row is locked (`FOR UPDATE`), so two clicks on Confirm run one after the other;
- the call must still be `awaiting_confirmation` and not past `expires_at`;
- the tool runs, the call becomes `confirmed` and a short reply is added, in **one transaction**;
- a second Confirm finds `confirmed` and returns the same result without running anything, and
  `support_tickets.action_id` is unique as a last line of defence.
The model can't confirm: it has no tool for that, and these are plain HTTP endpoints for the user.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.runtime import RuntimeSettings
from app.conversations import service as conversations
from app.conversations.tokens import estimate_message_tokens
from app.core.errors import AppError
from app.core.logging import get_logger
from app.db.models import Conversation, Message, ToolCallRecord, User
from app.tools.base import Tool, ToolContext, normalise
from app.tools.registry import BY_NAME

log = get_logger(__name__)


def is_expired(rec: ToolCallRecord, now: datetime | None = None) -> bool:
    return (
        rec.status == "awaiting_confirmation"
        and rec.expires_at is not None
        and rec.expires_at <= (now or datetime.now(UTC))
    )


def shown_status(rec: ToolCallRecord) -> str:
    """The status the customer sees: an unanswered action past its time is "expired"."""
    return "expired" if is_expired(rec) else rec.status


async def _load(
    db: AsyncSession, user: User, conversation_id: uuid.UUID, action_id: uuid.UUID
) -> tuple[Conversation, ToolCallRecord, Tool]:
    conversation = await conversations.get_owned(db, user.id, conversation_id, for_update=True)
    rec = await db.scalar(
        select(ToolCallRecord)
        .where(
            ToolCallRecord.id == action_id,
            ToolCallRecord.conversation_id == conversation.id,
            ToolCallRecord.user_id == user.id,
        )
        .with_for_update()
    )
    tool = BY_NAME.get(rec.tool) if rec else None
    if rec is None or tool is None or tool.effect == "read" or rec.status not in _DECIDABLE:
        raise AppError("not_found", "Action not found.", status_code=404)
    return conversation, rec, tool


_DECIDABLE = {"awaiting_confirmation", "confirmed", "rejected"}


async def confirm(
    db: AsyncSession,
    user: User,
    conversation_id: uuid.UUID,
    action_id: uuid.UUID,
    runtime: RuntimeSettings,
) -> tuple[ToolCallRecord, Message | None]:
    """Run a pending action once. Returns the call and the reply added (None when it already ran)."""
    conversation, rec, tool = await _load(db, user, conversation_id, action_id)
    if rec.status == "confirmed":
        return rec, None  # a double click or a replay: same result, nothing runs again
    if rec.status == "rejected":
        raise AppError("action_rejected", "This action was cancelled.", status_code=409)
    if is_expired(rec):
        raise AppError(
            "action_expired",
            "This action has expired. Ask the assistant again if you still need it.",
            status_code=409,
        )
    busy = await db.scalar(
        select(Message.id).where(Message.conversation_id == conversation.id, Message.status == "streaming")
    )
    if busy is not None:
        raise AppError(
            "conflict_in_progress",
            "A reply is still being generated in this conversation.",
            status_code=409,
            retryable=True,
        )

    args = tool.Input.model_validate(rec.arguments)
    ctx = ToolContext(
        db=db,
        user_id=user.id,
        conversation_id=conversation.id,
        runtime=runtime,
        is_admin=user.is_admin,
        action_id=rec.id,
    )
    try:
        result: dict[str, Any] = await asyncio.wait_for(tool.run(ctx, args), tool.timeout_s)
    except Exception as exc:
        await db.rollback()  # nothing half-done; the action stays pending and can be confirmed again
        log.warning("action.failed", tool=tool.name, error_type=type(exc).__name__)
        raise AppError(
            "action_failed",
            "That didn't work. Please try again in a moment.",
            status_code=502,
            retryable=True,
        ) from None

    rec.status = "confirmed"
    rec.decided_at = func.now()
    rec.result = normalise(result)
    text = tool.done_message(result)
    last = await db.scalar(select(func.max(Message.seq)).where(Message.conversation_id == conversation.id))
    reply = Message(
        conversation_id=conversation.id,
        seq=(last or 0) + 1,
        role="assistant",
        content=text,
        status="complete",
        reply_to_id=rec.message_id,
        token_estimate=estimate_message_tokens(text),
    )
    db.add(reply)
    conversation.updated_at = func.now()
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError(
            "conflict_in_progress",
            "Another request for this conversation is in progress.",
            status_code=409,
            retryable=True,
        ) from None
    await db.refresh(rec)
    await db.refresh(reply)
    log.info("action.confirmed", tool=rec.tool, action_id=str(rec.id))
    return rec, reply


async def reject(
    db: AsyncSession, user: User, conversation_id: uuid.UUID, action_id: uuid.UUID
) -> ToolCallRecord:
    """Cancel a pending action (also after it expired). Cancelling twice is fine; a done action stays done."""
    _, rec, _ = await _load(db, user, conversation_id, action_id)
    if rec.status == "confirmed":
        raise AppError("action_confirmed", "This action was already carried out.", status_code=409)
    if rec.status == "awaiting_confirmation":
        rec.status = "rejected"
        rec.decided_at = func.now()
        await db.commit()
        await db.refresh(rec)
        log.info("action.rejected", tool=rec.tool, action_id=str(rec.id))
    return rec
