from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class KnowledgeDocumentOut(BaseModel):
    """A company document as admins see it (§11.1)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    filename: str
    media_type: str
    size_bytes: int
    category: str | None
    enabled: bool
    status: str
    stage: str | None
    error_code: str | None
    warnings: dict[str, Any]
    page_count: int | None
    chunk_count: int | None
    indexed_at: datetime | None
    outdated: bool = False
    replaces_document_id: uuid.UUID | None
    uploaded_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentList(BaseModel):
    items: list[KnowledgeDocumentOut]


class KnowledgeDocumentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=64)
    enabled: bool | None = None

    @field_validator("title", "category")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return " ".join(v.split()) if v is not None else None


class AttachmentOut(BaseModel):
    """A customer's own file (§12.2). `ready` = it has a live index and can be used in answers."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    title: str
    media_type: str
    size_bytes: int
    status: str
    error_code: str | None
    warnings: dict[str, Any]
    page_count: int | None
    indexed_at: datetime | None
    created_at: datetime

    @property
    def ready(self) -> bool:
        return self.indexed_at is not None


class MyFileOut(AttachmentOut):
    conversation_title: str


class PageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    page_no: int | None
    text: str


class ChunkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ordinal: int
    page_start: int | None
    page_end: int | None
    heading: str | None
    text: str
    token_count: int
    embedding_model: str


class PagedPages(BaseModel):
    items: list[PageOut]
    total: int


class PagedChunks(BaseModel):
    items: list[ChunkOut]
    total: int
