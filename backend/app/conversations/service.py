"""Ownership-scoped conversation operations.

Every query filters by the authenticated user's id. A conversation that does not exist, is
deleted, or belongs to someone else is indistinguishable to the caller: 404 not_found.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.runtime import RuntimeSettings
from app.core.errors import AppError
from app.db.models import Conversation, Message, ToolCallRecord
from app.documents import service as documents
from app.documents.storage import Storage
from app.providers.registry import ModelRegistry, UnknownModelError
from app.schemas.conversations import ConversationCreate, ConversationUpdate, ModelSettingsIn

DEFAULT_TITLE = "New conversation"
LIST_LIMIT = 100


def _not_found() -> AppError:
    return AppError("not_found", "Conversation not found.", status_code=404)


def resolve_settings(
    registry: ModelRegistry,
    requested: ModelSettingsIn | None,
    current: dict[str, Any] | None = None,
    *,
    runtime: RuntimeSettings,
    is_admin: bool = False,
) -> dict[str, Any]:
    """Merge requested settings over current ones (or the admin's defaults) and validate them.

    V2 (docs/v2-architecture.md §11.4, §12.4): new chats start from the admin's default model,
    temperature and max tokens. Customers may only pick models the admin allowed (admins may use any
    registry model in their own chats), and budget + max tokens must fit the model's per-request ceiling.
    """
    current = current or {}
    req = requested or ModelSettingsIn()
    model_id = req.model or current.get("model") or runtime.default_model
    try:
        model = registry.get(model_id)
    except UnknownModelError:
        raise AppError("invalid_model", f"Model {model_id!r} is not available.", status_code=422) from None
    if req.model and not is_admin and model_id not in runtime.allowed_models:
        raise AppError("invalid_model", f"Model {model_id!r} is not available.", status_code=422)
    model_changed = model_id != current.get("model")

    default_max = (
        runtime.default_max_tokens if model_id == runtime.default_model else model.default_max_tokens
    )
    max_tokens = req.max_tokens or (None if model_changed else current.get("max_tokens")) or default_max
    if max_tokens > model.max_output_tokens:
        raise AppError(
            "invalid_settings",
            f"max_tokens must be at most {model.max_output_tokens} for {model_id}.",
            status_code=422,
        )
    ceiling = model.per_request_token_ceiling
    if req.max_tokens and ceiling and runtime.context_budget_tokens + max_tokens > ceiling:
        raise AppError(
            "invalid_settings",
            f"max_tokens must be at most {ceiling - runtime.context_budget_tokens} for {model_id} "
            "(the per-request limit of the AI service).",
            status_code=422,
        )
    temperature = (
        req.temperature
        if req.temperature is not None
        else current.get("temperature", runtime.default_temperature)
    )
    return {"model": model_id, "temperature": temperature, "max_tokens": max_tokens}


def _check_instructions(system_prompt: str | None, runtime: RuntimeSettings) -> None:
    limit = runtime.customer_instructions_max_chars
    if system_prompt and len(system_prompt) > limit:
        raise AppError(
            "invalid_settings",
            f"Your instructions for this chat are limited to {limit} characters.",
            status_code=422,
        )


async def list_conversations(db: AsyncSession, user_id: uuid.UUID) -> list[Conversation]:
    result = await db.scalars(
        select(Conversation)
        .where(Conversation.user_id == user_id, Conversation.deleted_at.is_(None))
        .order_by(Conversation.updated_at.desc(), Conversation.id)
        .limit(LIST_LIMIT)
    )
    return list(result)


async def get_owned(
    db: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, *, for_update: bool = False
) -> Conversation:
    stmt = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.user_id == user_id,
        Conversation.deleted_at.is_(None),
    )
    if for_update:
        stmt = stmt.with_for_update()
    conversation = await db.scalar(stmt)
    if conversation is None:
        raise _not_found()
    return conversation


async def create(
    db: AsyncSession,
    registry: ModelRegistry,
    user_id: uuid.UUID,
    data: ConversationCreate,
    default_system_prompt: str | None = None,
    *,
    runtime: RuntimeSettings,
    is_admin: bool = False,
) -> Conversation:
    # Explicit instructions are the customer's own and are capped. The default (V1 behaviour until the
    # V2 prompt work in step 5 composes business + customer instructions at request time) is not.
    if "system_prompt" in data.model_fields_set:
        _check_instructions(data.system_prompt, runtime)
        system_prompt = data.system_prompt
    else:
        system_prompt = default_system_prompt
    conversation = Conversation(
        user_id=user_id,
        title=data.title or DEFAULT_TITLE,
        system_prompt=system_prompt or None,
        settings=resolve_settings(registry, data.settings, runtime=runtime, is_admin=is_admin),
        temporary=data.temporary,
    )
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)
    return conversation


async def update(
    db: AsyncSession,
    registry: ModelRegistry,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    data: ConversationUpdate,
    *,
    runtime: RuntimeSettings,
    is_admin: bool = False,
) -> Conversation:
    conversation = await get_owned(db, user_id, conversation_id)
    fields = data.model_fields_set
    if "title" in fields:
        conversation.title = data.title or DEFAULT_TITLE
    if "system_prompt" in fields:
        _check_instructions(data.system_prompt, runtime)
        conversation.system_prompt = data.system_prompt
    if "settings" in fields and data.settings is not None:
        conversation.settings = resolve_settings(
            registry, data.settings, conversation.settings, runtime=runtime, is_admin=is_admin
        )
    await db.commit()
    await db.refresh(conversation)
    return conversation


async def soft_delete(
    db: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, storage: Storage | None = None
) -> None:
    """Hide the chat and permanently delete its files, pages, chunks and excerpts (O17, §5.3), and (V4) its
    tool calls, whose results may hold the customer's data. Messages stay (known limitation). Refused
    while a reply is generating (§10.7)."""
    conversation = await get_owned(db, user_id, conversation_id, for_update=True)
    if await documents.generating_in(db, conversation_id):
        raise AppError(
            "conflict_in_progress",
            "A reply is still being generated. Stop it first, then delete the chat.",
            status_code=409,
            retryable=True,
        )
    keys = await documents.delete_conversation_attachments(db, conversation_id)
    await db.execute(sa_delete(ToolCallRecord).where(ToolCallRecord.conversation_id == conversation_id))
    conversation.deleted_at = datetime.now(UTC)
    await db.commit()
    if storage is not None:
        for key in keys:
            storage.delete(key)  # after the commit


async def list_messages(db: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID) -> list[Message]:
    await get_owned(db, user_id, conversation_id)
    result = await db.scalars(
        select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq)
    )
    return list(result)
