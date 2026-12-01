"""Runtime settings: one validated store, edited by admins, applied from the next message.

docs/v2-architecture.md §11.4 (owner decisions O20 and idea E). `.env` provides the first values (seeds);
after that the admin panel is the source of truth.

Two levels of validation:
- **Field rules** (types and ranges): always enforced, also when loading stored values. A stored value
  that no longer passes (for example a model removed from models.toml) falls back to its seed and is
  reported, so a bad row can never break chat.
- **Cross-field rules** (`problems`): the token-budget arithmetic and the model registry. Enforced when an
  admin saves. Env seeds are not blocked by them (tests use tiny budgets on purpose); the doctor and the
  settings page report any problem instead.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.conversations.tokens import estimate_message_tokens
from app.core.config import Settings
from app.core.logging import get_logger
from app.db.models import AppSettings
from app.providers.registry import ModelRegistry

log = get_logger(__name__)

ADMIN_INSTRUCTIONS_MAX_CHARS = 2000
# The smallest user message that must always fit next to the system message and minimum evidence.
MIN_MESSAGE_RESERVE_TOKENS = 200
DEFAULT_TEMPERATURE = 0.3
LOAD_RETRY_S = 30.0


class RuntimeSettings(BaseModel):
    """Every admin-editable setting, with its range. Unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid")

    # Assistant
    business_name: str = Field(min_length=1, max_length=100)
    instructions: str = Field(default="", max_length=ADMIN_INSTRUCTIONS_MAX_CHARS)
    support_contact: str = Field(default="", max_length=300)
    welcome_message: str = Field(default="", max_length=500)
    general_answers_enabled: bool = True
    # Models
    default_model: str = Field(min_length=1, max_length=128)
    allowed_models: list[str] = Field(min_length=1, max_length=50)
    default_temperature: float = Field(default=DEFAULT_TEMPERATURE, ge=0.0, le=2.0)
    default_max_tokens: int = Field(ge=1, le=32768)
    summarization_enabled: bool = False
    # Token budget and retrieval
    context_budget_tokens: int = Field(ge=256, le=120_000)
    evidence_budget_tokens: int = Field(ge=0, le=120_000)
    evidence_min_tokens: int = Field(ge=0, le=120_000)
    attachment_evidence_tokens: int = Field(ge=0, le=120_000)
    attachment_inline_max_tokens: int = Field(ge=0, le=120_000)
    retrieval_top_k: int = Field(ge=1, le=20)
    retrieval_min_score: float = Field(ge=0.0, le=1.0)
    customer_instructions_max_chars: int = Field(ge=0, le=4000)
    # RAG techniques (V3.5: every V3 technique switchable here; measured in docs/eval/, explained by
    # app/retrieval/techniques.py). Defaults are the V3 adopted configuration.
    retrieval_mode: Literal["vector", "hybrid"] = "hybrid"
    hybrid_candidates: int = Field(default=20, ge=1, le=100)
    rrf_k: int = Field(default=60, ge=1, le=1000)
    rerank_enabled: bool = True
    rerank_candidates: int = Field(default=10, ge=2, le=50)
    query_rewrite_enabled: bool = False
    query_rewrite_history_turns: int = Field(default=4, ge=1, le=10)
    keyword_rescue_top_n: int = Field(default=0, ge=0, le=10)
    mmr_lambda: float = Field(default=1.0, ge=0.0, le=1.0)
    compression_sentences: int = Field(default=0, ge=0, le=20)
    # Tools (V4, docs/v4-plan.md): off until an admin switches them on; the bounds keep a turn inside the
    # free tier's 8,000 tokens per minute (every step resends the tool descriptions, decision #73).
    tools_enabled: bool = False
    tool_max_steps: int = Field(default=3, ge=1, le=5)
    tool_max_calls_per_step: int = Field(default=3, ge=1, le=5)
    # V4 step 5: how long the customer has to confirm an action the assistant prepared (a ticket).
    tool_confirmation_minutes: int = Field(default=30, ge=5, le=1440)
    # V4 step 6: tools switched off one by one in Admin -> Tools (by name); the model never sees them.
    disabled_tools: list[str] = Field(default_factory=list, max_length=50)
    # V5 memory (docs/v5-plan.md): off until an admin switches it on; then each customer opts in.
    memory_enabled: bool = False
    memory_auto_extract: bool = True
    memory_extract_every: int = Field(default=3, ge=1, le=20)  # customer messages between extractions
    memory_top_k: int = Field(default=5, ge=1, le=10)
    # Calibrated on the memory evaluation with bge-small (docs/eval/memory.md, decision #90).
    memory_min_score: float = Field(default=0.42, ge=0.0, le=1.0)
    memory_budget_tokens: int = Field(default=300, ge=50, le=1000)
    memory_context_days: int = Field(default=90, ge=7, le=365)
    memory_max_per_user: int = Field(default=200, ge=10, le=1000)
    # Access and limits
    registration_open: bool = True
    daily_token_limit_per_user: int = Field(default=0, ge=0, le=100_000_000)
    usage_day_timezone: str = "UTC"
    knowledge_gap_log_enabled: bool = True

    # Embedding model (§8.4). Server-owned: changed only through the switch endpoints, never by a
    # settings save. None = the EMBEDDING_MODEL from .env (before the first switch).
    embedding_model_active: str | None = Field(default=None, max_length=200)
    embedding_model_target: str | None = Field(default=None, max_length=200)

    @field_validator("usage_day_timezone")
    @classmethod
    def _valid_timezone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("must be an IANA time zone name, e.g. UTC or Asia/Kolkata") from None
        return v

    @field_validator("allowed_models")
    @classmethod
    def _unique_models(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(v))

    @classmethod
    def seed(cls, settings: Settings, registry: ModelRegistry) -> RuntimeSettings:
        """First values, taken from `.env`. Strings are cut to their limits so a seed always loads."""
        default_model = registry.get(registry.default_model)
        return cls(
            business_name=(settings.business_name or "Our company")[:100],
            instructions=settings.default_system_prompt[:ADMIN_INSTRUCTIONS_MAX_CHARS],
            support_contact=settings.support_contact[:300],
            welcome_message=settings.welcome_message[:500],
            general_answers_enabled=settings.general_answers_enabled,
            default_model=default_model.id,
            allowed_models=[m.id for m in registry.all()],
            default_temperature=DEFAULT_TEMPERATURE,
            default_max_tokens=default_model.default_max_tokens,
            summarization_enabled=settings.context_summarization,
            context_budget_tokens=settings.context_budget_tokens,
            evidence_budget_tokens=settings.evidence_budget_tokens,
            evidence_min_tokens=settings.evidence_min_tokens,
            attachment_evidence_tokens=settings.attachment_evidence_tokens,
            attachment_inline_max_tokens=settings.attachment_inline_max_tokens,
            retrieval_top_k=settings.retrieval_top_k,
            retrieval_min_score=settings.retrieval_min_score,
            customer_instructions_max_chars=settings.customer_instructions_max_chars,
            retrieval_mode=settings.retrieval_mode,
            hybrid_candidates=settings.hybrid_candidates,
            rrf_k=settings.rrf_k,
            rerank_enabled=True,  # on when a model is loaded (RERANK_MODEL decides what loads)
            rerank_candidates=settings.rerank_candidates,
            query_rewrite_enabled=settings.query_rewrite_enabled,
            keyword_rescue_top_n=settings.keyword_rescue_top_n,
            mmr_lambda=settings.selection_mmr_lambda,
            compression_sentences=settings.evidence_compression_sentences,
            tools_enabled=settings.tools_enabled,
            memory_enabled=settings.memory_enabled,
            registration_open=settings.registration_open,
            daily_token_limit_per_user=settings.daily_token_limit_per_user,
            usage_day_timezone=settings.usage_day_timezone,
            knowledge_gap_log_enabled=settings.knowledge_gap_log_enabled,
        )


# Settings that change what the retrieval pipeline does: what an evaluation run records and can override.
TECHNIQUE_FIELDS: tuple[str, ...] = (
    "retrieval_mode",
    "hybrid_candidates",
    "rrf_k",
    "rerank_enabled",
    "rerank_candidates",
    "query_rewrite_enabled",
    "query_rewrite_history_turns",
    "retrieval_top_k",
    "retrieval_min_score",
    "keyword_rescue_top_n",
    "mmr_lambda",
    "compression_sentences",
    "evidence_budget_tokens",
)


def technique_config(rs: RuntimeSettings) -> dict[str, Any]:
    return {k: getattr(rs, k) for k in TECHNIQUE_FIELDS}


# ------------------------------------------------------------------------ budget arithmetic


def worst_case_system_tokens(rs: RuntimeSettings) -> int:
    """Largest system message 1 any chat can produce with these settings (§11.4, the value S):
    the real platform rules and business text, plus a full-length customer preferences section."""
    from app.retrieval.prompt import system_message

    return estimate_message_tokens(
        system_message(
            business_name=rs.business_name,
            instructions=rs.instructions,
            customer_preferences="x" * rs.customer_instructions_max_chars or None,
            support_contact=rs.support_contact,
            general_answers=True,
        )
    )


@dataclass(frozen=True)
class BudgetPreview:
    system_tokens: int
    evidence_tokens: int
    min_message_tokens: int
    history_tokens: int
    request_tokens: int
    messages_per_minute: float | None


def budget_preview(rs: RuntimeSettings, registry: ModelRegistry) -> BudgetPreview:
    """What the admin's budget bar shows: where the context budget goes, and the free-tier pace."""
    s = worst_case_system_tokens(rs)
    left = rs.context_budget_tokens - s - rs.evidence_budget_tokens - MIN_MESSAGE_RESERVE_TOKENS
    request = rs.context_budget_tokens + rs.default_max_tokens
    tpm = None
    try:
        tpm = registry.get(rs.default_model).tokens_per_minute
    except ValueError:
        pass
    return BudgetPreview(
        system_tokens=s,
        evidence_tokens=rs.evidence_budget_tokens,
        min_message_tokens=MIN_MESSAGE_RESERVE_TOKENS,
        history_tokens=max(0, left),
        request_tokens=request,
        messages_per_minute=round(tpm / request, 1) if tpm else None,
    )


def problems(rs: RuntimeSettings, registry: ModelRegistry) -> list[dict[str, str]]:
    """Cross-field rules (§11.4). Empty list = the settings are consistent."""
    out: list[dict[str, str]] = []

    def bad(field: str, message: str) -> None:
        out.append({"field": field, "message": message})

    known = {m.id for m in registry.all()}
    for model_id in rs.allowed_models:
        if model_id not in known:
            bad("allowed_models", f"{model_id!r} is not an available model.")
    if rs.default_model not in known:
        bad("default_model", f"{rs.default_model!r} is not an available model.")
    elif rs.default_model not in rs.allowed_models:
        bad("default_model", "The default model must be one of the allowed models.")
    else:
        model = registry.get(rs.default_model)
        if rs.default_max_tokens > model.max_output_tokens:
            bad("default_max_tokens", f"At most {model.max_output_tokens} for {model.id}.")

    s = worst_case_system_tokens(rs)
    if s + rs.evidence_min_tokens + MIN_MESSAGE_RESERVE_TOKENS > rs.context_budget_tokens:
        bad(
            "context_budget_tokens",
            f"Too small: the system message can take {s} tokens, plus {rs.evidence_min_tokens} minimum "
            f"evidence and {MIN_MESSAGE_RESERVE_TOKENS} for the message. Raise the budget or shorten the "
            "instructions.",
        )
    if rs.query_rewrite_enabled and rs.default_model not in known:
        bad("query_rewrite_enabled", "Query rewriting uses the default model, which is not available.")
    if rs.keyword_rescue_top_n and rs.retrieval_mode != "hybrid":
        bad("keyword_rescue_top_n", "Keyword rescue needs hybrid search (keyword ranks exist only there).")
    if rs.evidence_min_tokens > rs.evidence_budget_tokens:
        bad("evidence_min_tokens", "Can't be larger than the evidence budget.")
    max_evidence = rs.context_budget_tokens - s - MIN_MESSAGE_RESERVE_TOKENS
    if rs.evidence_budget_tokens > max_evidence:
        bad(
            "evidence_budget_tokens",
            f"At most {max(0, max_evidence)} with the current budget and instructions.",
        )
    if rs.attachment_evidence_tokens > rs.evidence_budget_tokens:
        bad("attachment_evidence_tokens", "Can't be larger than the evidence budget.")
    if rs.attachment_inline_max_tokens > rs.attachment_evidence_tokens:
        bad("attachment_inline_max_tokens", "Can't be larger than the customer-file share.")
    from app.tools.registry import BY_NAME  # here: the tools import this module

    for name in rs.disabled_tools:
        if name not in BY_NAME:
            bad("disabled_tools", f"{name!r} is not a tool.")
    for model_id in rs.allowed_models:
        if model_id not in known:
            continue
        ceiling = registry.get(model_id).per_request_token_ceiling
        if ceiling and rs.context_budget_tokens + rs.default_max_tokens > ceiling:
            bad(
                "context_budget_tokens",
                f"Budget plus max reply tokens ({rs.context_budget_tokens + rs.default_max_tokens}) exceeds "
                f"what {model_id} accepts per request ({ceiling}).",
            )
    return out


# ------------------------------------------------------------------------ store


def merge_lenient(seed: RuntimeSettings, stored: dict[str, Any], registry: ModelRegistry) -> RuntimeSettings:
    """Stored values over the seed; any value that fails its field rule falls back to the seed."""
    data = seed.model_dump()
    for key, value in (stored or {}).items():
        if key not in data:
            continue  # a setting that no longer exists
        candidate = {**data, key: value}
        try:
            RuntimeSettings.model_validate(candidate)
        except ValidationError:
            log.warning("settings.stored_value_invalid", field=key)
            continue
        data[key] = value
    rs = RuntimeSettings.model_validate(data)
    # A model removed from models.toml must not break every chat (G52): fall back to the registry default.
    known = {m.id for m in registry.all()}
    allowed = [m for m in rs.allowed_models if m in known] or [registry.default_model]
    default = rs.default_model if rs.default_model in known else registry.default_model
    if default not in allowed:
        allowed = [default, *allowed]
    if allowed != rs.allowed_models or default != rs.default_model:
        log.warning("settings.model_fallback", default_model=default)
        rs = rs.model_copy(update={"allowed_models": allowed, "default_model": default})
    return rs


class SettingsConflict(Exception):
    pass


class RuntimeSettingsStore:
    """In-process cache of the settings row (single API process, docs/decisions.md #8)."""

    def __init__(self, settings: Settings, registry: ModelRegistry, organization_id: uuid.UUID) -> None:
        self.registry = registry
        self.organization_id = organization_id
        self.seed = RuntimeSettings.seed(settings, registry)
        self.current: RuntimeSettings = self.seed
        self.version = 0
        self.loaded = False
        self._lock = asyncio.Lock()
        self._retry_at = 0.0

    async def load(self, db: AsyncSession) -> RuntimeSettings:
        row = await db.get(AppSettings, self.organization_id)
        if row is None:
            self.current, self.version = self.seed, 0
        else:
            self.current = merge_lenient(self.seed, row.data, self.registry)
            self.version = row.version
        self.loaded = True
        return self.current

    async def ensure_loaded(self, sessionmaker: async_sessionmaker[AsyncSession]) -> RuntimeSettings:
        """Load once (the DB may have been down at startup); afterwards a plain cache read.
        While the DB is unreachable the seeds are served, and loading is retried at most every 30 s."""
        if self.loaded or time.monotonic() < self._retry_at:
            return self.current
        async with self._lock:
            if not self.loaded and time.monotonic() >= self._retry_at:
                try:
                    async with sessionmaker() as db:
                        await self.load(db)
                except Exception as exc:
                    self._retry_at = time.monotonic() + LOAD_RETRY_S
                    log.warning("settings.load_failed", error_type=type(exc).__name__)
        return self.current

    async def save(
        self, db: AsyncSession, new: RuntimeSettings, *, expected_version: int, actor_id: uuid.UUID | None
    ) -> int:
        """Persist with optimistic concurrency. Raises SettingsConflict if someone saved meanwhile.
        The caller commits (together with the audit event); call `applied` after the commit."""
        result = await db.execute(
            update(AppSettings)
            .where(
                AppSettings.organization_id == self.organization_id, AppSettings.version == expected_version
            )
            .values(data=new.model_dump(), version=expected_version + 1, updated_by=actor_id)
            .returning(AppSettings.version)
        )
        version = result.scalar_one_or_none()
        if version is None:
            raise SettingsConflict
        return version

    def applied(self, new: RuntimeSettings, version: int) -> None:
        self.current, self.version, self.loaded = new, version, True

    async def stored_version(self, db: AsyncSession) -> int:
        return (
            await db.scalar(
                select(AppSettings.version).where(AppSettings.organization_id == self.organization_id)
            )
            or 0
        )
