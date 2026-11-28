from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.admin.runtime import RuntimeSettings


class BudgetPreviewOut(BaseModel):
    system_tokens: int
    evidence_tokens: int
    min_message_tokens: int
    history_tokens: int
    request_tokens: int
    messages_per_minute: float | None


class SettingsOut(BaseModel):
    version: int
    settings: RuntimeSettings
    # Cross-field rules that the stored values currently break (normally empty; see §11.4).
    problems: list[dict[str, str]]
    budget: BudgetPreviewOut


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=0)
    settings: RuntimeSettings


class AdminUserOut(BaseModel):
    id: uuid.UUID
    email: str
    role: Literal["admin", "customer"]
    role_source: Literal["env", "cli", "admin", "signup"]
    disabled: bool
    created_at: datetime
    last_active_at: datetime | None = None


class AdminUserList(BaseModel):
    items: list[AdminUserOut]
    next_cursor: str | None


class AdminUserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["admin", "customer"] | None = None
    disabled: bool | None = None


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_user_id: uuid.UUID | None
    actor_email: str | None = None
    action: str
    target_type: str | None
    target_id: str | None
    details: dict[str, Any]
    created_at: datetime


class AuditList(BaseModel):
    items: list[AuditEventOut]
    next_cursor: str | None


class UsageMetrics(BaseModel):
    requests: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    errors: int
    cancelled: int
    limit_hits: int
    avg_latency_ms: int | None
    p95_latency_ms: int | None
    avg_ttft_ms: int | None


class UsageRow(UsageMetrics):
    key: str
    label: str | None


class UsageTotals(UsageMetrics):
    errors_by_code: dict[str, int]


class UsageReport(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    from_: str = Field(alias="from")
    to: str
    timezone: str
    group_by: Literal["day", "model", "user"]
    totals: UsageTotals
    rows: list[UsageRow]
    daily_limit: dict[str, Any]
    free_tier: dict[str, Any]


class AssistantInfo(BaseModel):
    """The public subset of the settings, for every signed-in user (§5.4)."""

    business_name: str
    welcome_message: str
    allowed_models: list[str]
    customer_instructions_max_chars: int
    attachment_max_bytes: int
    attachment_wait_max_s: int
    source_url: str
