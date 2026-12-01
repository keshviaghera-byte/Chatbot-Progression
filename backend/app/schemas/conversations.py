from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_SYSTEM_PROMPT_CHARS = 4000


class ModelSettingsIn(BaseModel):
    """Per-conversation model settings. Unset fields fall back to the model's defaults."""

    model: str | None = Field(default=None, max_length=128)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)


class ModelSettings(BaseModel):
    model: str
    temperature: float
    max_tokens: int


class ConversationCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    system_prompt: str | None = Field(default=None, max_length=MAX_SYSTEM_PROMPT_CHARS)
    settings: ModelSettingsIn | None = None
    # V5: a temporary chat never reads or writes memory. Only set when creating (PATCH ignores it).
    temporary: bool = False

    @field_validator("title", "system_prompt")
    @classmethod
    def _blank_to_none(cls, v: str | None) -> str | None:
        return v.strip() or None if v is not None else None


class ConversationUpdate(ConversationCreate):
    """PATCH: only fields present in the body are changed. `system_prompt: null` clears it."""


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    system_prompt: str | None
    settings: ModelSettings
    temporary: bool = False
    created_at: datetime
    updated_at: datetime


class CitationOut(BaseModel):
    """A cited source as the customer sees it (§10.5, O7/O16). Never scores or document IDs."""

    label: str
    kind: str
    title: str
    page_start: int | None
    page_end: int | None
    heading: str | None
    excerpt: str | None
    # available | document_updated | document_removed | file_deleted
    status: str


class SummaryRow(BaseModel):
    label: str
    value: str


class ActionOut(BaseModel):
    """V4 step 5: a step that waits for (or got) the customer's decision: the confirmation card."""

    id: uuid.UUID
    summary: list[SummaryRow]
    expires_at: datetime | None
    outcome: str | None = None  # e.g. "Ticket TKT-000012", once confirmed


class ToolStepOut(BaseModel):
    """V4: a tool step of a reply as the customer sees it: a label and an outcome, never raw results."""

    step: int
    name: str
    label: str
    status: str  # a tool status, or "expired" for an action nobody confirmed in time
    action: ActionOut | None = None


class MemoryRef(BaseModel):
    """V5: a memory a reply was given (the owner's own memory: its text is theirs to see)."""

    id: uuid.UUID
    text: str


class MemoryChangeOut(BaseModel):
    """V5: a memory learned from the customer's message (the "Memory updated · Undo" notice)."""

    id: uuid.UUID
    text: str
    change: str  # added | updated | forgot
    previous_text: str | None = None


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    citations: list[CitationOut] = []
    tools: list[ToolStepOut] = []
    memories: list[MemoryRef] = []
    memory_changes: list[MemoryChangeOut] = []

    id: uuid.UUID
    seq: int
    role: str
    content: str
    status: str
    error_code: str | None
    client_message_id: uuid.UUID | None
    reply_to_id: uuid.UUID | None
    created_at: datetime


class ActionDecisionOut(BaseModel):
    """V4 step 5: after Confirm / Cancel: the step's new state and, after a confirm, the reply added."""

    step: ToolStepOut
    message: MessageOut | None = None
