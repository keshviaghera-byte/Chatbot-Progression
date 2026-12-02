"""Chat turn orchestration (docs/v1-architecture.md §5).

A turn has two phases:

1. `prepare_*` (inside the request, before streaming starts). Everything that can be rejected
   with a normal JSON error happens here: ownership, validation, idempotency, concurrency, context
   budget. It persists the user message (new turns) and an assistant placeholder with
   status=streaming, then commits.
2. `generate` (an async generator driving the SSE response). It streams provider output to the
   client and ALWAYS finalises the assistant row and an llm_calls usage row: on success, on a
   provider error, and on client disconnect/cancellation (shielded from cancellation).
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin import usage
from app.admin.ids import DEFAULT_ORG_ID
from app.admin.runtime import RuntimeSettings
from app.chat import rag
from app.conversations import service as conversations
from app.conversations.context import SUMMARY_PREFIX, build_context, compute_budget
from app.conversations.tokens import estimate_message_tokens
from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.versions import prompt_version
from app.db.models import (
    Conversation,
    Document,
    KnowledgeGap,
    LlmCall,
    Memory,
    Message,
    MessageMemory,
    MessageSource,
    ToolCallRecord,
    User,
)
from app.embeddings.base import Embedder
from app.memory import extract as memory_extract
from app.memory import service as memory_service
from app.providers.base import (
    ChatMessage,
    ChatRequest,
    Finish,
    ProviderAdapter,
    ProviderError,
    ProviderStreamInterrupted,
    ProviderToolUseFailed,
    TextDelta,
    ToolCall,
    ToolCallEvent,
    Usage,
    UsageEvent,
)
from app.providers.registry import ModelInfo, ModelRegistry
from app.providers.routing import for_model
from app.retrieval import citations, masking, prompt, search
from app.retrieval.rewrite import INSTRUCTIONS as REWRITE_INSTRUCTIONS
from app.retrieval.rewrite import Rewrite, rewrite_query
from app.retrieval.trace import retrieval_trace
from app.tools import base as tools_base
from app.tools.registry import tools_for_turn

log = get_logger(__name__)

RETRYABLE_STATUSES = ("failed", "partial", "cancelled")
# V6: when saving a finished reply fails (database briefly down), retry after these pauses (~1 minute).
FINALISE_RETRY_DELAYS_S = (2.0, 4.0, 8.0, 16.0, 30.0)
TITLE_MAX_CHARS = 60

# User-facing messages. Provider details stay in logs.
_PUBLIC_ERRORS: dict[str, tuple[str, bool]] = {
    "provider_rate_limited": (
        "The AI service is busy right now (rate limit). Please try again shortly.",
        True,
    ),
    # V6: every model that could answer is rate limited or failing (app/providers/routing.py).
    "service_busy": ("All AI models are busy right now. Please try again in a minute.", True),
    "provider_unavailable": ("The AI service is temporarily unavailable. Please try again.", True),
    "provider_timeout": ("The AI service took too long to respond. Please try again.", True),
    "provider_stream_interrupted": ("The response was interrupted. You can retry it.", True),
    "provider_bad_response": ("The AI service returned an unexpected response. Please try again.", True),
    "provider_bad_request": ("The AI service could not process this request.", False),
    "tool_use_failed": ("The AI service could not complete this request. Please try again.", True),
    "context_too_large": ("This conversation is too long for the selected model.", False),
    "request_too_large": ("This request is larger than the AI service currently allows. Shorten it.", False),
    "provider_auth": ("The AI service is not configured correctly. Please contact support.", False),
    "provider_not_configured": ("The AI service is not configured on the server.", False),
}


def public_error(err: ProviderError) -> dict[str, Any]:
    message, retryable = _PUBLIC_ERRORS.get(err.code, ("The AI service failed to respond.", err.retryable))
    return {"code": err.code, "message": message, "retryable": retryable, "retry_after": err.retry_after}


@dataclass
class Turn:
    """Everything `generate` needs; plain values only (no live ORM objects across sessions)."""

    user_id: uuid.UUID
    conversation_id: uuid.UUID
    assistant_message_id: uuid.UUID
    assistant_seq: int
    request: ChatRequest
    estimated_input_tokens: int
    history_dropped: int
    user_message: dict[str, Any] | None = None  # present for new turns, not for retries
    # When set, summarise history up to this seq in the background after a successful reply.
    summarize_through_seq: int | None = None
    request_id: str | None = field(
        default_factory=lambda: structlog.contextvars.get_contextvars().get("request_id")
    )
    # V2 retrieval (§10): the numbered sources sent with this request (customer-safe fields + excerpt).
    sources: list[dict[str, Any]] = field(default_factory=list)
    evidence_tokens: int = 0
    retrieval_ms: int | None = None
    # Set when this question could become a knowledge-gap entry (§10.6), with the best KB score seen.
    gap_question: str | None = None
    best_kb_score: float | None = None
    # V3 step 3: what retrieval did for this turn (app/retrieval/trace.py), logged with chat.turn_finished.
    trace: dict[str, Any] = field(default_factory=dict)
    # V4: the tools offered in this turn (empty = a plain reply, as before V4) and what they cost per step.
    tools: dict[str, tools_base.Tool] = field(default_factory=dict)
    tool_tokens: int = 0
    token_ceiling: int | None = None
    # V5: the memories given to the model in this turn ({id, text}), shown as "Used N memories".
    memories: list[dict[str, str]] = field(default_factory=list)
    # V5: extract memories after this reply: "explicit" (at once, before `done`) or "automatic" (background).
    memory_extract: str | None = None
    memory_through_seq: int | None = None
    limit_exempt: bool = False
    # V6: version of the fixed instructions sent with this turn (app/core/versions.py).
    prompt_version: str | None = None


class ChatService:
    def __init__(
        self,
        *,
        settings: Settings,
        registry: ModelRegistry,
        provider: ProviderAdapter,
        sessionmaker: async_sessionmaker[AsyncSession],
        runtime: RuntimeSettings,
        embedder: Embedder | None = None,
        reranker: Any = None,
    ) -> None:
        self.settings = settings
        self.reranker = reranker  # V3 step 5 (app/retrieval/rerank.py); None = search order
        self.registry = registry
        self.provider = provider
        self.sessionmaker = sessionmaker
        # Admin-editable settings, snapshotted for this request (docs/v2-architecture.md §11.4).
        self.runtime = runtime
        self.embedder = embedder

    # ------------------------------------------------------------------ phase 1: prepare

    async def prepare_new_turn(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        client_message_id: uuid.UUID,
        content: str,
        *,
        limit_exempt: bool = False,
    ) -> Turn:
        text = content.strip()
        if not text:
            raise AppError("empty_message", "Please enter a message.", status_code=422)
        if len(text) > self.settings.max_message_chars:
            raise AppError(
                "message_too_long",
                f"Messages are limited to {self.settings.max_message_chars} characters.",
                status_code=413,
            )

        # V2: decide whether to search and embed the question BEFORE taking the row lock (G47).
        await conversations.get_owned(db, user_id, conversation_id)
        plan = await rag.plan_and_embed(
            db,
            embedder=self.embedder,
            user_id=user_id,
            conversation_id=conversation_id,
            text=text,
            rewriter=await self._rewriter(db, user_id, limit_exempt),
            rewrite_turns=self.runtime.query_rewrite_history_turns,
        )

        prefetched = await self._prefetch(db, plan)  # V6: search + rerank without holding a connection
        conversation = await conversations.get_owned(db, user_id, conversation_id, for_update=True)
        await self._reject_duplicate(db, conversation_id, client_message_id)
        await self._reject_in_progress(db, conversation_id)
        gathered = await self._gather(db, plan, user_id, conversation_id, prefetched)
        memory_on = await self._memory_on(db, user_id, conversation)
        recalled = await self._recall(db, user_id, conversation, plan, text, memory_on)

        history = await self._history(db, conversation_id)
        model, request, built, evidence, used = self._build_request(
            conversation, history, text, plan, gathered, recalled
        )
        await self._check_daily_limit(db, user_id, conversation_id, request, built, limit_exempt)

        next_seq = (history[-1].seq if history else 0) + 1
        extract = await self._extract_trigger(db, conversation, text, memory_on)
        user_msg = Message(
            conversation_id=conversation_id,
            seq=next_seq,
            role="user",
            content=text,
            status="complete",
            client_message_id=client_message_id,
            token_estimate=estimate_message_tokens(text),
        )
        db.add(user_msg)
        await db.flush()
        assistant = Message(
            conversation_id=conversation_id,
            seq=next_seq + 1,
            role="assistant",
            content="",
            status="streaming",
            reply_to_id=user_msg.id,
        )
        db.add(assistant)
        await db.flush()
        sources = self._add_sources(db, assistant.id, evidence)
        memories = await self._record_memories(db, assistant.id, used)
        self._record_rewrite(db, plan, user_id, conversation_id)
        if next_seq == 1 and await _has_placeholder_title(db, conversation):
            conversation.title = _title_from(text)
        conversation.updated_at = func.now()
        await self._commit_guarded(db)

        return Turn(
            user_id=user_id,
            conversation_id=conversation_id,
            assistant_message_id=assistant.id,
            assistant_seq=assistant.seq,
            request=request,
            estimated_input_tokens=built.estimated_tokens,
            history_dropped=built.history_dropped,
            summarize_through_seq=self._summary_target(built),
            user_message={
                "id": str(user_msg.id),
                "seq": user_msg.seq,
                "client_message_id": str(client_message_id),
            },
            **self._turn_retrieval(text, evidence, sources, plan, gathered),
            **self._turn_tools(model),
            memories=memories,
            memory_extract=extract,
            memory_through_seq=next_seq,
            limit_exempt=limit_exempt,
        )

    async def prepare_retry(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        assistant_message_id: uuid.UUID,
        *,
        limit_exempt: bool = False,
    ) -> Turn:
        # The question of the reply being retried, embedded before the lock (retrieval runs again, §10.7).
        await conversations.get_owned(db, user_id, conversation_id)
        pre = await db.scalar(
            select(Message).where(
                Message.id == assistant_message_id, Message.conversation_id == conversation_id
            )
        )
        pre_question = (
            await db.scalar(select(Message).where(Message.id == pre.reply_to_id))
            if pre and pre.reply_to_id
            else None
        )
        plan = rag.Plan()
        if pre_question is not None:
            plan = await rag.plan_and_embed(
                db,
                embedder=self.embedder,
                user_id=user_id,
                conversation_id=conversation_id,
                text=pre_question.content,
                before_seq=pre_question.seq,
                rewriter=await self._rewriter(db, user_id, limit_exempt),
                rewrite_turns=self.runtime.query_rewrite_history_turns,
            )

        prefetched = await self._prefetch(db, plan)
        conversation = await conversations.get_owned(db, user_id, conversation_id, for_update=True)
        await self._reject_in_progress(db, conversation_id)
        history = await self._history(db, conversation_id)
        target = next((m for m in history if m.id == assistant_message_id and m.role == "assistant"), None)
        if target is None:
            raise AppError("not_found", "Message not found.", status_code=404)
        if target.status not in RETRYABLE_STATUSES:
            raise AppError(
                "not_retryable", "Only failed or interrupted replies can be retried.", status_code=409
            )
        if target.seq != history[-1].seq:
            raise AppError("retry_not_latest", "Only the most recent reply can be retried.", status_code=409)
        question = next((m for m in history if m.id == target.reply_to_id), None)
        if question is None:
            raise AppError(
                "not_retryable", "The original question for this reply is missing.", status_code=409
            )

        prior = [m for m in history if m.seq < question.seq]
        gathered = await self._gather(db, plan, user_id, conversation_id, prefetched)
        memory_on = await self._memory_on(db, user_id, conversation)
        recalled = await self._recall(db, user_id, conversation, plan, question.content, memory_on)
        model, request, built, evidence, used = self._build_request(
            conversation, prior, question.content, plan, gathered, recalled
        )
        await self._check_daily_limit(db, user_id, conversation_id, request, built, limit_exempt)

        target.status = "streaming"
        target.content = ""
        target.error_code = None
        await db.execute(delete(MessageSource).where(MessageSource.message_id == target.id))
        # V4: the retried reply runs its tools again; the failed attempt's steps would be misleading.
        await db.execute(delete(ToolCallRecord).where(ToolCallRecord.message_id == target.id))
        await db.execute(delete(MessageMemory).where(MessageMemory.message_id == target.id))
        sources = self._add_sources(db, target.id, evidence)
        memories = await self._record_memories(db, target.id, used)
        self._record_rewrite(db, plan, user_id, conversation_id)
        conversation.updated_at = func.now()
        await self._commit_guarded(db)

        return Turn(
            user_id=user_id,
            conversation_id=conversation_id,
            assistant_message_id=target.id,
            assistant_seq=target.seq,
            request=request,
            estimated_input_tokens=built.estimated_tokens,
            history_dropped=built.history_dropped,
            summarize_through_seq=self._summary_target(built),
            **self._turn_retrieval(question.content, evidence, sources, plan, gathered),
            **self._turn_tools(model),
            memories=memories,
        )

    # ------------------------------------------------------------------ retrieval helpers

    async def _rewriter(
        self, db: AsyncSession, user_id: uuid.UUID, limit_exempt: bool
    ) -> rag.Rewriter | None:
        """V3.5 query rewriting (admin switch). Not offered when the user has already used up today's
        tokens: the turn would be refused anyway, so it must not spend an LLM call first."""
        if not self.runtime.query_rewrite_enabled or self.embedder is None:
            return None
        if self.runtime.daily_token_limit_per_user and not limit_exempt:
            window = usage.day_window(self.runtime.usage_day_timezone)
            if await usage.used_tokens(db, user_id, window.start) >= self.runtime.daily_token_limit_per_user:
                return None
        try:
            model = self.registry.get(self.runtime.default_model)
        except ValueError:
            return None

        async def rewrite(turns: list[tuple[str, str]], message: str) -> Rewrite | None:
            return await rewrite_query(self.provider, model, turns, message, max_turns=len(turns))

        return rewrite

    def _record_rewrite(
        self, db: AsyncSession, plan: rag.Plan, user_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> None:
        """One llm_calls row per successful rewrite (kind 'rewrite'; counts toward the daily limit)."""
        if plan.rewrite is None:
            return
        u = plan.rewrite.usage
        db.add(
            LlmCall(
                user_id=user_id,
                conversation_id=conversation_id,
                provider=self.provider.name,
                model=plan.rewrite.model or self.runtime.default_model,
                requested_model=self.runtime.default_model,
                task="rewrite",
                route=plan.rewrite.route,
                prompt_version=prompt_version("rewrite", REWRITE_INSTRUCTIONS),
                input_tokens=u.input_tokens if u else None,
                output_tokens=u.output_tokens if u else None,
                total_tokens=u.total_tokens if u else None,
                usage_source="provider" if u else "none",
                latency_ms=plan.rewrite.ms,
                status="complete",
                kind="rewrite",
                request_id=structlog.contextvars.get_contextvars().get("request_id"),
            )
        )

    async def _prefetch(self, db: AsyncSession, plan: rag.Plan) -> rag.Prefetched | None:
        return await rag.prefetch_knowledge(
            db,
            plan=plan,
            embedder=self.embedder,
            runtime=self.runtime,
            retrieval_mode=self.runtime.retrieval_mode,
            hybrid_candidates=self.runtime.hybrid_candidates,
            rrf_k=self.runtime.rrf_k,
            reranker=self.reranker if self.runtime.rerank_enabled else None,
            rerank_candidates=self.runtime.rerank_candidates,
        )

    async def _gather(
        self,
        db: AsyncSession,
        plan: rag.Plan,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        prefetched: rag.Prefetched | None = None,
    ) -> rag.Gathered:
        return await rag.gather(
            db,
            plan=plan,
            embedder=self.embedder,
            runtime=self.runtime,
            user_id=user_id,
            conversation_id=conversation_id,
            wait_max_s=self.settings.attachment_wait_max_s,
            retrieval_mode=self.runtime.retrieval_mode,
            hybrid_candidates=self.runtime.hybrid_candidates,
            rrf_k=self.runtime.rrf_k,
            reranker=self.reranker if self.runtime.rerank_enabled else None,
            rerank_candidates=self.runtime.rerank_candidates,
            prefetched=prefetched,
        )

    @staticmethod
    def _add_sources(
        db: AsyncSession, message_id: uuid.UUID, evidence: search.Evidence
    ) -> list[dict[str, Any]]:
        """One message_sources row per numbered source (cited is set when the reply is saved)."""
        out: list[dict[str, Any]] = []
        for s in evidence.sources:
            c = s.candidate
            db.add(
                MessageSource(
                    message_id=message_id,
                    label=s.label,
                    kind=c.kind,
                    document_id=c.document_id,
                    chunk_id=c.chunk_id,
                    chunk_ordinal=c.ordinal,
                    index_version=c.index_version,
                    document_title=c.title[:200],
                    page_start=c.page_start,
                    page_end=c.page_end,
                    heading=c.heading,
                    excerpt=search.excerpt_of(c),
                    score=c.score,
                    rank=c.rank,
                    cited=False,
                )
            )
            out.append(
                {
                    "label": s.label,
                    "kind": c.kind,
                    "title": c.title,
                    "page_start": c.page_start,
                    "page_end": c.page_end,
                    "heading": c.heading,
                    "excerpt": search.excerpt_of(c),
                    "status": "available",
                }
            )
        return out

    def _turn_retrieval(
        self,
        text: str,
        evidence: search.Evidence,
        sources: list[dict[str, Any]],
        plan: rag.Plan,
        gathered: rag.Gathered,
    ) -> dict[str, Any]:
        uses_files = any(s.candidate.kind == "attachment" for s in evidence.sources)
        gap = (
            self.runtime.knowledge_gap_log_enabled
            and evidence.kb_hits == 0
            and not uses_files
            and len(text.split()) >= 4
        )
        return {
            "sources": sources,
            "evidence_tokens": evidence.tokens,
            "retrieval_ms": gathered.retrieval_ms if evidence.searched else None,
            "gap_question": text if gap else None,
            "best_kb_score": evidence.best_kb_score,
            "trace": retrieval_trace(plan, gathered, evidence, min_score=self.runtime.retrieval_min_score),
        }

    async def _memory_on(self, db: AsyncSession, user_id: uuid.UUID, conversation: Conversation) -> bool:
        """V5: memory is on for the shop and this customer, and this isn't a temporary chat."""
        if not self.runtime.memory_enabled or conversation.temporary or self.embedder is None:
            return False
        return await db.scalar(select(User.memory_enabled).where(User.id == user_id)) is True

    async def _recall(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        conversation: Conversation,
        plan: rag.Plan,
        text: str,
        memory_on: bool,
    ) -> list[tuple[Memory, float | None]]:
        """V5: the customer's memories relevant to this message, or none. Never fails the turn."""
        if not memory_on:
            return []
        try:
            vec = plan.query_vec or await anyio.to_thread.run_sync(self.embedder.embed_query, text)
            return await memory_service.retrieve(db, self.embedder, user_id, vec, self.runtime)
        except Exception as exc:
            log.warning("memory.recall_failed", error_type=type(exc).__name__)
            return []

    async def _extract_trigger(
        self, db: AsyncSession, conversation: Conversation, text: str, memory_on: bool
    ) -> str | None:
        """V5: extract after this reply? At once for "remember…", else every memory_extract_every customer
        messages (counting this one) when automatic extraction is on."""
        if not memory_on:
            return None
        if memory_extract.is_explicit(text):
            return "explicit"
        if not self.runtime.memory_auto_extract:
            return None
        pending = await db.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.conversation_id == conversation.id,
                Message.role == "user",
                Message.seq > (conversation.memory_through_seq or 0),
            )
        )
        return "automatic" if (pending or 0) + 1 >= self.runtime.memory_extract_every else None

    async def _extract_memories(self, turn: Turn) -> list[dict[str, Any]]:
        """Run one extraction for this turn; never raises (the chat is never affected)."""
        try:
            outcome = await memory_extract.extract(
                self.sessionmaker,
                self.provider,
                self.embedder,
                self.runtime,
                user_id=turn.user_id,
                conversation_id=turn.conversation_id,
                through_seq=turn.memory_through_seq or 0,
                trigger=turn.memory_extract or "automatic",
                model=self.runtime.default_model,
                limit_exempt=turn.limit_exempt,
            )
            return outcome.changes
        except Exception:
            log.exception("memory.extract_crashed")
            return []

    def _schedule_memory(self, turn: Turn) -> None:
        task = asyncio.create_task(self._extract_memories(turn))
        BACKGROUND_TASKS.add(task)
        task.add_done_callback(BACKGROUND_TASKS.discard)

    async def _record_memories(
        self, db: AsyncSession, message_id: uuid.UUID, used: list[tuple[Memory, float | None]]
    ) -> list[dict[str, str]]:
        for memory, score in used:
            db.add(MessageMemory(message_id=message_id, memory_id=memory.id, score=score))
            memory.use_count += 1
            memory.last_used_at = func.now()
        return [{"id": str(m.id), "text": m.text} for m, _ in used]

    def _turn_tools(self, model: ModelInfo) -> dict[str, Any]:
        tools = tools_for_turn(self.runtime, model)
        specs = [t.spec() for t in tools.values()]
        return {
            "tools": tools,
            "tool_tokens": tools_base.spec_tokens(specs),
            "token_ceiling": model.per_request_token_ceiling,
            "prompt_version": self._chat_prompt_version(bool(specs)),
        }

    def _chat_prompt_version(self, tools_offered: bool) -> str:
        """V6: the instructions of a chat turn without anything customer-specific."""
        system = prompt.system_message(
            business_name=self.runtime.business_name,
            instructions=self.runtime.instructions,
            customer_preferences=None,
            support_contact=self.runtime.support_contact,
            general_answers=self.runtime.general_answers_enabled,
        )
        return prompt_version(
            "chat", system, prompt.TOOL_RULES if tools_offered else "", prompt.MEMORY_HEADER
        )

    # ------------------------------------------------------------------ phase 2: generate

    async def generate(self, turn: Turn) -> AsyncIterator[dict[str, Any]]:
        """Yield SSE events ({"event", "data"}) and always persist the outcome."""
        structlog.contextvars.bind_contextvars(
            conversation_id=str(turn.conversation_id), message_id=str(turn.assistant_message_id)
        )
        parts: list[str] = []
        usage: Usage | None = None
        attempts = 1
        finish_reason: str | None = None
        error: ProviderError | None = None
        internal_failure = False
        status = "cancelled"  # unless we reach a definite outcome below
        start = time.perf_counter()
        ttft_ms: int | None = None
        content, cited, checked = "", [], False
        outcomes: list[tuple[int, tools_base.ToolOutcome]] = []
        notes: list[str] = []
        # V6: the model that actually answered (a fallback may take over before the first output).
        served_model, route = turn.request.model, "primary"

        try:
            if turn.user_message:
                yield {"event": "user_message", "data": turn.user_message}
            yield {
                "event": "assistant_started",
                "data": {
                    "id": str(turn.assistant_message_id),
                    "seq": turn.assistant_seq,
                    "model": turn.request.model,
                },
            }
            if turn.memories:
                yield {"event": "memories_used", "data": {"memories": turn.memories}}
            try:
                # V4 (docs/v4-plan.md §C): model step -> tools -> model step ..., at most tool_max_steps tool
                # steps; the last step is sent without tools, which forces a text answer (decision #73).
                messages = list(turn.request.messages)
                step = 0
                tools_withdrawn = False
                while True:
                    offer = bool(turn.tools) and step < self.runtime.tool_max_steps and not tools_withdrawn
                    if offer and not self._fits(turn, messages):
                        offer = False  # results so far + the tools would exceed one request's limit
                    request = dataclasses.replace(
                        turn.request,
                        messages=messages,
                        tools=turn.request.tools if offer else (),
                        # V6: no switching models once a tool has run in this turn.
                        allow_fallback=not outcomes,
                    )
                    if served_model != request.model:
                        # A fallback answered an earlier step: later steps stay on it.
                        request = for_model(request, self.registry.get(served_model))
                    parts = []  # the reply is the last step's text; earlier text is a progress note
                    calls: list[ToolCall] = []
                    try:
                        async with aclosing(self.provider.stream(request)) as stream:
                            async for event in stream:
                                if isinstance(event, TextDelta):
                                    if ttft_ms is None:
                                        ttft_ms = _ms_since(start)
                                    parts.append(event.text)
                                    yield {"event": "delta", "data": {"text": event.text}}
                                elif isinstance(event, ToolCallEvent):
                                    calls.append(event.call)
                                elif isinstance(event, UsageEvent):
                                    usage = _add_usage(usage, event.usage)
                                elif isinstance(event, Finish):
                                    attempts = max(attempts, event.attempts)
                                    finish_reason = event.reason
                                    _log_rate_limit(event.rate_limit)
                                    served_model = event.model or served_model
                                    if event.route == "fallback":
                                        route = "fallback"
                    except ProviderToolUseFailed:
                        if not offer:
                            raise
                        # The provider rejected the model's tool call: ask once more without tools.
                        log.warning("chat.tool_use_failed", step=step)
                        tools_withdrawn = True
                        if parts:
                            notes.append("".join(parts).strip())
                        continue
                    if not (calls and offer):
                        break
                    note = "".join(parts).strip()
                    if note:
                        notes.append(note)
                    parts = []  # the note is not the reply (also if the turn is stopped during the tools)
                    step += 1
                    yield {
                        "event": "tool_started",
                        "data": {
                            "step": step,
                            "note": note,
                            "calls": [
                                {
                                    "id": c.id,
                                    "name": c.name,
                                    "label": tools_base.label_for(turn.tools, c.name, c.arguments),
                                }
                                for c in calls
                            ],
                        },
                    }
                    step_outcomes = await self._run_tools(turn, calls)
                    for o in step_outcomes:
                        outcomes.append((step, o))
                        yield {
                            "event": "tool_finished",
                            "data": {"step": step, "id": o.call.id, "name": o.call.name, "status": o.status},
                        }
                        if o.status == "awaiting_confirmation":
                            yield {"event": "confirmation_required", "data": self._pending(step, o, turn)}
                    if any(o.status == "awaiting_confirmation" for o in step_outcomes):
                        # Plan §D: an action stops the tool loop; the model only explains what to confirm.
                        tools_withdrawn = True
                    messages = [
                        *messages,
                        ChatMessage("assistant", note, tool_calls=tuple(calls)),
                        *(
                            ChatMessage("tool", o.model_content(), tool_call_id=o.call.id)
                            for o in step_outcomes
                        ),
                    ]
                status = "complete"
            except ProviderError as exc:
                error = exc
                attempts = exc.attempts
                served_model = getattr(exc, "model", None) or served_model
                if served_model != turn.request.model:
                    route = "fallback"
                status = "partial" if parts or isinstance(exc, ProviderStreamInterrupted) else "failed"
            except Exception:
                internal_failure = True
                status = "partial" if parts else "failed"
                raise

            if status == "complete":
                content, cited = _check_citations("".join(parts), turn.sources)
                checked = True
                yield {
                    "event": "citations",
                    "data": {"citations": [s for s in turn.sources if s["label"] in cited]},
                }
                yield {
                    "event": "usage",
                    "data": {
                        "input_tokens": usage.input_tokens if usage else None,
                        "output_tokens": usage.output_tokens if usage else None,
                        "estimated_input_tokens": turn.estimated_input_tokens,
                        "ttft_ms": ttft_ms,
                        "latency_ms": _ms_since(start),
                    },
                }
                if turn.memory_extract == "explicit":
                    # Decision #84: "remember…" is saved at the end of this reply, so the notice shows now.
                    changes = await self._extract_memories(turn)
                    if changes:
                        yield {"event": "memory_updated", "data": {"changes": changes}}
                yield {
                    "event": "done",
                    "data": {
                        "id": str(turn.assistant_message_id),
                        "status": "complete",
                        "finish_reason": finish_reason,
                    },
                }
            else:
                yield {
                    "event": "error",
                    "data": {**public_error(error), "id": str(turn.assistant_message_id), "status": status},
                }
        finally:
            # Runs on success, error, client disconnect (GeneratorExit) and task cancellation.
            # Shielded so a cancelled request still records what happened.
            if not checked:  # partial, cancelled or failed replies get the same marker check (§10.4)
                content, cited = _check_citations("".join(parts), turn.sources)
            with anyio.CancelScope(shield=True):
                await self._finalise(
                    turn,
                    content=content,
                    cited=cited,
                    status=status,
                    error_code=_outcome_code(status, error, internal_failure, finish_reason),
                    usage=usage,
                    attempts=attempts,
                    ttft_ms=ttft_ms,
                    latency_ms=_ms_since(start),
                    tool_outcomes=outcomes,
                    notes=notes,
                    served_model=served_model,
                    route=route,
                )
            if status == "complete" and turn.summarize_through_seq is not None:
                self._schedule_summary(turn)
            if status == "complete" and turn.memory_extract == "automatic":
                self._schedule_memory(turn)

    # ------------------------------------------------------------------ tools (V4)

    def _fits(self, turn: Turn, messages: list[ChatMessage]) -> bool:
        """Whether another step with tools stays under one request's token limit (free tier)."""
        if turn.token_ceiling is None:
            return True
        size = sum(estimate_message_tokens(m.content) for m in messages) + turn.tool_tokens
        size += sum(estimate_message_tokens(c.arguments) for m in messages for c in m.tool_calls)
        return size + turn.request.max_tokens <= turn.token_ceiling

    async def _run_tools(self, turn: Turn, calls: list[ToolCall]) -> list[tools_base.ToolOutcome]:
        """Run one step's calls in order (each with its own session); calls over the limit are skipped."""

        @asynccontextmanager
        async def context():
            async with self.sessionmaker() as db:
                yield tools_base.ToolContext(
                    db=db, user_id=turn.user_id, conversation_id=turn.conversation_id, runtime=self.runtime
                )

        out = []
        limit = self.runtime.tool_max_calls_per_step
        pending = False
        for i, call in enumerate(calls):
            if i >= limit:
                out.append(
                    tools_base.ToolOutcome(call, "skipped", error=f"At most {limit} tool calls per step.")
                )
                continue
            tool = turn.tools.get(call.name)
            if pending and tool is not None and tool.effect != "read":
                # One action to confirm at a time: the customer decides on one card, not a list.
                out.append(
                    tools_base.ToolOutcome(
                        call, "skipped", error="One action at a time: the customer must confirm the first."
                    )
                )
                continue
            outcome = await tools_base.execute(turn.tools, call, context)
            pending = pending or outcome.status == "awaiting_confirmation"
            log.info("tool.called", tool=call.name, status=outcome.status, latency_ms=outcome.latency_ms)
            out.append(outcome)
        return out

    @staticmethod
    def _pending(step: int, o: tools_base.ToolOutcome, turn: Turn) -> dict[str, Any]:
        """The confirmation card's data while streaming (the messages API returns the same later)."""
        tool = turn.tools[o.call.name]
        return {
            "step": step,
            "id": o.call.id,
            "action": {
                "id": str(o.record_id),
                "summary": tool.summary(tool.Input.model_validate(o.arguments)),
                "expires_at": o.expires_at.isoformat() if o.expires_at else None,
            },
        }

    # ------------------------------------------------------------------ summaries

    def _summary_target(self, built: Any) -> int | None:
        if not self.runtime.summarization_enabled:
            return None
        if built.history_dropped < self.settings.summary_min_new_messages:
            return None
        return built.dropped_through_seq

    def _schedule_summary(self, turn: Turn) -> None:
        task = asyncio.create_task(
            self._summarize(turn.user_id, turn.conversation_id, turn.summarize_through_seq)
        )
        BACKGROUND_TASKS.add(task)
        task.add_done_callback(BACKGROUND_TASKS.discard)

    async def _summarize(
        self, user_id: uuid.UUID, conversation_id: uuid.UUID, through_seq: int | None
    ) -> None:
        """Fold messages (previous summary point, through_seq] into the conversation summary."""
        if through_seq is None:
            return
        start = time.perf_counter()
        try:
            async with self.sessionmaker() as db:
                conversation = await db.scalar(
                    select(Conversation).where(
                        Conversation.id == conversation_id, Conversation.user_id == user_id
                    )
                )
                if conversation is None:
                    return
                done_through = conversation.summary_through_seq or 0
                if through_seq <= done_through:
                    return  # already covered (e.g. by a concurrent run)
                rows = list(
                    await db.scalars(
                        select(Message)
                        .where(
                            Message.conversation_id == conversation_id,
                            Message.seq > done_through,
                            Message.seq <= through_seq,
                            Message.status.in_(("complete", "partial", "cancelled")),
                        )
                        .order_by(Message.seq)
                    )
                )
                lines = [
                    ("Customer: " if m.role == "user" else "Assistant: ") + m.content
                    for m in rows
                    if m.content
                ]
                # Keep the summarisation request itself within the context budget.
                transcript = "\n".join(lines)[-max(1000, self.runtime.context_budget_tokens * 3) :]
                model = self.registry.get(
                    (conversation.settings or {}).get("model") or self.registry.default_model
                )
                previous = f"Existing summary:\n{conversation.summary}\n\n" if conversation.summary else ""
                result = await self.provider.complete(
                    ChatRequest(
                        model=model.id,
                        messages=[
                            ChatMessage("system", SUMMARY_INSTRUCTIONS),
                            ChatMessage("user", f"{previous}New messages:\n{transcript}"),
                        ],
                        max_tokens=self.settings.summary_max_tokens,
                        temperature=0.2,
                        reasoning_effort=model.reasoning_effort if model.reasoning else None,
                        task="summary",
                    )
                )
                summary = result.text.strip()
                if summary:
                    await db.execute(
                        update(Conversation)
                        .where(
                            Conversation.id == conversation_id,
                            # optimistic check: never overwrite a newer summary
                            func.coalesce(Conversation.summary_through_seq, 0) == done_through,
                        )
                        .values(summary=summary, summary_through_seq=through_seq)
                    )
                usage = result.usage
                db.add(
                    LlmCall(
                        user_id=user_id,
                        conversation_id=conversation_id,
                        provider=self.provider.name,
                        model=result.model or model.id,
                        requested_model=model.id,
                        task="summary",
                        route=result.route,
                        prompt_version=prompt_version("summary", SUMMARY_INSTRUCTIONS),
                        input_tokens=usage.input_tokens if usage else None,
                        output_tokens=usage.output_tokens if usage else None,
                        total_tokens=usage.total_tokens if usage else None,
                        usage_source="provider" if usage else "none",
                        latency_ms=_ms_since(start),
                        attempts=result.attempts,
                        status="summary",
                        kind="summary",
                    )
                )
                await db.commit()
                log.info(
                    "chat.summary_updated", conversation_id=str(conversation_id), through_seq=through_seq
                )
        except Exception as exc:  # best effort: the next turn simply trims again
            log.warning(
                "chat.summary_failed", conversation_id=str(conversation_id), error_type=type(exc).__name__
            )

    # ------------------------------------------------------------------ helpers

    def _customer_preferences(self, conversation: Conversation) -> str | None:
        """The chat's own instructions (O18). Chats created before V2 step 5 copied the business
        instructions into this field; those copies are not customer preferences."""
        own = (conversation.system_prompt or "").strip()
        if not own or own in {self.runtime.instructions.strip(), self.settings.default_system_prompt.strip()}:
            return None
        return own

    def _model_for(self, conversation: Conversation) -> ModelInfo:
        wanted = (conversation.settings or {}).get("model") or self.runtime.default_model
        try:
            return self.registry.get(wanted)
        except ValueError:  # removed from models.toml: fall back to the default (G52)
            log.warning("chat.model_fallback", model=wanted)
            return self.registry.get(self.registry.default_model)

    def _build_request(
        self,
        conversation: Conversation,
        history: list[Message],
        text: str,
        plan: rag.Plan | None = None,
        gathered: rag.Gathered | None = None,
        recalled: list[tuple[Memory, float | None]] | None = None,
    ):
        """Context with the V2 budget (§10.2): required = system message + new message; then evidence
        (customer files first, down to the minimum); then the summary; then history. Dropped in reverse."""
        plan = plan or rag.Plan()
        gathered = gathered or rag.Gathered()
        settings = conversation.settings or {}
        model = self._model_for(conversation)
        max_tokens = min(int(settings.get("max_tokens") or model.default_max_tokens), model.max_output_tokens)
        budget = compute_budget(
            configured_budget=self.runtime.context_budget_tokens,
            context_window=model.context_window,
            max_output_tokens=max_tokens,
            safety_margin=self.settings.context_safety_margin_tokens,
        )
        system1 = prompt.system_message(
            business_name=self.runtime.business_name,
            instructions=self.runtime.instructions,
            customer_preferences=self._customer_preferences(conversation),
            support_contact=self.runtime.support_contact,
            general_answers=self.runtime.general_answers_enabled,
        )
        # V4: tools offered in this turn. Their descriptions are resent on every step, so they come off the
        # context budget like the system message (decision #73).
        tools = tools_for_turn(self.runtime, model)
        specs = tuple(t.spec() for t in tools.values())
        tool_tokens = tools_base.spec_tokens(specs)
        if specs:
            system1 += "\n\n" + prompt.TOOL_RULES
            budget -= tool_tokens
        user_text = prompt.escape_untrusted(text)
        required = estimate_message_tokens(system1) + estimate_message_tokens(user_text)
        if required > budget:
            raise AppError(
                "message_too_long",
                "This message is too long for the assistant to process. Please shorten it.",
                status_code=413,
            )
        # V5: the customer's memories, at most memory_budget_tokens, before the evidence. When the budget is
        # tight they go first: documents beat memories for business questions (docs/v5-plan.md §D).
        used: list[tuple[Memory, float | None]] = []
        memory_msg = None
        for memory, score in recalled or []:
            candidate = prompt.memory_message([m.text for m, _ in used] + [memory.text])
            if estimate_message_tokens(candidate) > self.runtime.memory_budget_tokens:
                break
            used.append((memory, score))
        if used:
            memory_msg = prompt.memory_message([m.text for m, _ in used])
            if required + estimate_message_tokens(memory_msg) + self.runtime.evidence_min_tokens > budget:
                used, memory_msg = [], None
            else:
                required += estimate_message_tokens(memory_msg)
        header_tokens = estimate_message_tokens(
            prompt.evidence_message([], searched=True, notes=gathered.notes)
        )
        if plan.searched:
            evidence = search.select_evidence(
                attachment_candidates=gathered.attachment_candidates,
                kb_candidates=gathered.kb_candidates,
                runtime=self.runtime,
                available_tokens=budget - required - header_tokens,
                query=plan.query_text,
            )
            minimum = min(self.runtime.evidence_min_tokens, evidence.relevant_tokens)
            if evidence.relevant_tokens and evidence.tokens < minimum:
                raise AppError(
                    "message_too_long",
                    "Please shorten your message so the assistant can use your documents.",
                    status_code=413,
                )
        else:
            evidence = search.Evidence(searched=False)
        evidence_msg = prompt.evidence_message(
            [s.block() for s in evidence.sources], searched=plan.searched, notes=gathered.notes
        )
        remaining = budget - required - estimate_message_tokens(evidence_msg)

        summary = conversation.summary if self.runtime.summarization_enabled else None
        if summary:
            # A summary may never crowd out the current message: cap it at a third of the budget.
            max_chars = int(budget / 3 * 4)
            if len(summary) > max_chars:
                summary = summary[: max(0, max_chars - 1)].rstrip() + "…"
            summary = prompt.escape_untrusted(summary)
            if estimate_message_tokens(SUMMARY_PREFIX + summary) > remaining:
                summary = None  # dropped before evidence (§10.2)
        if summary and conversation.summary_through_seq:
            history = [m for m in history if m.seq > conversation.summary_through_seq]
        built = build_context(
            system_prompt=system1,
            history=[_clean_history(m) for m in history],
            user_message=user_text,
            budget_tokens=budget,
            summary=summary,
            extra_system=[m for m in (memory_msg, evidence_msg) if m],
        )
        built = dataclasses.replace(built, estimated_tokens=built.estimated_tokens + tool_tokens)
        # Free-tier guard: one request larger than the per-minute token limit can never succeed.
        ceiling = model.per_request_token_ceiling
        if ceiling and built.estimated_tokens + max_tokens > ceiling:
            raise AppError(
                "request_too_large",
                "This request is larger than the AI service allows per minute. "
                "Shorten it or lower max tokens.",
                status_code=413,
            )
        request = ChatRequest(
            model=model.id,
            messages=built.messages,
            max_tokens=max_tokens,
            temperature=settings.get("temperature"),
            reasoning_effort=model.reasoning_effort if model.reasoning else None,
            tools=specs,
        )
        return model, request, built, evidence, used

    async def _check_daily_limit(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        conversation_id: uuid.UUID,
        request: ChatRequest,
        built: Any,
        exempt: bool,
    ) -> None:
        """Daily token limit (docs/v2-architecture.md §10.1 step 7): before anything is saved or sent."""
        await usage.check_daily_limit(
            db,
            self.runtime,
            user_id=user_id,
            exempt=exempt,
            estimated_request_tokens=built.estimated_tokens + request.max_tokens,
            conversation_id=conversation_id,
            model=request.model,
            provider=self.provider.name,
        )

    async def _history(self, db: AsyncSession, conversation_id: uuid.UUID) -> list[Message]:
        return list(
            await db.scalars(
                select(Message).where(Message.conversation_id == conversation_id).order_by(Message.seq)
            )
        )

    async def _reject_duplicate(
        self, db: AsyncSession, conversation_id: uuid.UUID, client_message_id: uuid.UUID
    ) -> None:
        existing = await db.scalar(
            select(Message).where(
                Message.conversation_id == conversation_id, Message.client_message_id == client_message_id
            )
        )
        if existing is None:
            return
        reply = await db.scalar(select(Message).where(Message.reply_to_id == existing.id))
        raise AppError(
            "duplicate",
            "This message was already sent.",
            status_code=409,
            details={
                "user_message_id": str(existing.id),
                "assistant_message_id": str(reply.id) if reply else None,
                "assistant_status": reply.status if reply else None,
            },
        )

    async def _reject_in_progress(self, db: AsyncSession, conversation_id: uuid.UUID) -> None:
        active = await db.scalar(
            select(Message).where(Message.conversation_id == conversation_id, Message.status == "streaming")
        )
        if active is None:
            return
        cutoff = datetime.now(UTC) - timedelta(seconds=self.settings.stale_stream_after_s)
        if active.updated_at < cutoff:
            # Abandoned (e.g. the server died mid-stream): release the lock instead of blocking forever.
            active.status = "failed"
            active.error_code = "abandoned"
            await db.flush()
            log.warning("chat.stale_stream_released", message_id=str(active.id))
            return
        raise AppError(
            "conflict_in_progress",
            "A reply is still being generated in this conversation.",
            status_code=409,
            retryable=True,
        )

    @staticmethod
    async def _commit_guarded(db: AsyncSession) -> None:
        try:
            await db.commit()
        except IntegrityError:
            # Lost a race with a concurrent request (unique seq / one-streaming / client id).
            await db.rollback()
            raise AppError(
                "conflict_in_progress",
                "Another request for this conversation is in progress.",
                status_code=409,
                retryable=True,
            ) from None

    @staticmethod
    def _retry_finalise(turn: Turn, write: Callable[[], Awaitable[None]]) -> None:
        message_id = str(turn.assistant_message_id)

        async def retry() -> None:
            for delay in FINALISE_RETRY_DELAYS_S:
                await asyncio.sleep(delay)
                try:
                    await write()
                except Exception as exc:
                    log.warning(
                        "chat.finalise_retry_failed", message_id=message_id, error_type=type(exc).__name__
                    )
                    continue
                log.info("chat.finalise_recovered", message_id=message_id)
                return
            log.error("chat.finalise_gave_up", message_id=message_id)  # the stale-stream release takes over

        task = asyncio.create_task(retry(), name=f"finalise-retry-{message_id}")
        BACKGROUND_TASKS.add(task)
        task.add_done_callback(BACKGROUND_TASKS.discard)

    async def _finalise(
        self,
        turn: Turn,
        *,
        content: str,
        status: str,
        error_code: str | None,
        usage: Usage | None,
        attempts: int,
        ttft_ms: int | None,
        latency_ms: int,
        cited: list[str] | None = None,
        tool_outcomes: list[tuple[int, tools_base.ToolOutcome]] | None = None,
        notes: list[str] | None = None,
        served_model: str | None = None,
        route: str = "primary",
    ) -> None:
        cited = cited or []
        tool_outcomes = tool_outcomes or []

        async def write() -> None:
            async with self.sessionmaker() as db:
                if turn.sources:
                    await db.execute(
                        update(MessageSource)
                        .where(MessageSource.message_id == turn.assistant_message_id)
                        .values(cited=MessageSource.label.in_(cited or [""]))
                    )
                await db.execute(
                    update(Message)
                    .where(Message.id == turn.assistant_message_id)
                    .values(
                        content=content,
                        status=status,
                        error_code=error_code,
                        token_estimate=estimate_message_tokens(content) if content else 0,
                    )
                )
                db.add(
                    LlmCall(
                        user_id=turn.user_id,
                        conversation_id=turn.conversation_id,
                        message_id=turn.assistant_message_id,
                        provider=self.provider.name,
                        model=served_model or turn.request.model,
                        requested_model=turn.request.model,
                        task="chat",
                        route=route,
                        prompt_version=turn.prompt_version,
                        input_tokens=usage.input_tokens if usage else None,
                        output_tokens=usage.output_tokens if usage else None,
                        total_tokens=usage.total_tokens if usage else None,
                        estimated_input_tokens=turn.estimated_input_tokens,
                        usage_source="provider" if usage else "none",
                        ttft_ms=ttft_ms,
                        latency_ms=latency_ms,
                        attempts=attempts,
                        status=status,
                        error_code=error_code,
                        request_id=turn.request_id,
                        retrieval_ms=turn.retrieval_ms,
                        evidence_tokens=turn.evidence_tokens or None,
                        sources_count=len(turn.sources) if turn.retrieval_ms is not None else None,
                    )
                )
                for position, (step, o) in enumerate(tool_outcomes):
                    db.add(
                        ToolCallRecord(
                            id=o.record_id,
                            conversation_id=turn.conversation_id,
                            message_id=turn.assistant_message_id,
                            user_id=turn.user_id,
                            tool=o.call.name[:64],
                            call_id=o.call.id[:128],
                            step=step,
                            position=position,
                            arguments=o.arguments,
                            status=o.status,
                            result=o.result,
                            error=o.error,
                            latency_ms=o.latency_ms,
                            expires_at=o.expires_at,
                        )
                    )
                await db.execute(
                    update(Conversation)
                    .where(Conversation.id == turn.conversation_id)
                    .values(updated_at=func.now())
                )
                await db.commit()

        try:
            await write()
        except Exception:
            # Never mask the original outcome. V6 (fault tests, docs/eval/performance.md): if the database was
            # briefly down, keep trying in the background, so the reply doesn't stay "streaming" (which blocks
            # the chat) until the stale-stream release minutes later.
            log.exception("chat.finalise_failed", message_id=str(turn.assistant_message_id))
            self._retry_finalise(turn, write)
            return
        if turn.sources or turn.retrieval_ms is not None:
            log.info("citations.checked", cited=len(cited), provided=len(turn.sources))
        if status == "complete" and turn.gap_question and not cited:
            await self._log_gap(turn)

        event: dict[str, Any] = {
            "status": status,
            "model": turn.request.model,
            "input_tokens": usage.input_tokens if usage else None,
            "output_tokens": usage.output_tokens if usage else None,
            "estimated_input_tokens": turn.estimated_input_tokens,
            "history_dropped": turn.history_dropped,
            "ttft_ms": ttft_ms,
            "latency_ms": latency_ms,
            "attempts": attempts,
            "error_code": error_code,
        }
        if turn.trace:
            event["trace"] = {
                **turn.trace,
                "llm": {
                    "model": turn.request.model,
                    "status": status,
                    "ttft_ms": ttft_ms,
                    "latency_ms": latency_ms,
                },
                "answer": {"cited": cited, "provided": [s["label"] for s in turn.sources]},
            }
        if turn.memories:
            event.setdefault("trace", {})["memory"] = {"used": len(turn.memories)}  # never the text
        if turn.tools:
            event.setdefault("trace", {})["tools"] = {
                "offered": sorted(turn.tools),
                "steps": max((s for s, _ in tool_outcomes), default=0),
                "notes": len(notes or []),
                "calls": [
                    {"step": s, "tool": o.call.name, "status": o.status, "ms": o.latency_ms}
                    for s, o in tool_outcomes
                ],
            }
        if self.settings.log_content:
            event["content"] = content
        (log.info if status == "complete" else log.warning)("chat.turn_finished", **event)

    async def _log_gap(self, turn: Turn) -> None:
        """Anonymised knowledge-gap entry (O8): masked question only, no user or chat. Best effort."""
        masked = masking.mask(turn.gap_question or "")
        if not masked.strip():
            return
        try:
            async with self.sessionmaker() as db:
                stmt = pg_insert(KnowledgeGap).values(
                    organization_id=DEFAULT_ORG_ID,
                    question_masked=masked,
                    question_hash=masking.question_hash(masked),
                    occurrences=1,
                    best_score=turn.best_kb_score,
                    status="open",
                )
                stmt = stmt.on_conflict_do_update(
                    constraint="uq_knowledge_gaps_hash",
                    set_={
                        "occurrences": KnowledgeGap.occurrences + 1,
                        "last_seen_at": func.now(),
                        "status": "open",
                        "best_score": func.greatest(KnowledgeGap.best_score, stmt.excluded.best_score),
                    },
                )
                await db.execute(stmt)
                await db.commit()
            log.info("gap.logged")
        except Exception as exc:
            log.warning("gap.log_failed", error_type=type(exc).__name__)


def _add_usage(total: Usage | None, more: Usage) -> Usage:
    """Usage of a turn with several model steps: the sum (None stays None only if every step lacks it)."""
    if total is None:
        return more

    def plus(a: int | None, b: int | None) -> int | None:
        return None if a is None and b is None else (a or 0) + (b or 0)

    return Usage(
        input_tokens=plus(total.input_tokens, more.input_tokens),
        output_tokens=plus(total.output_tokens, more.output_tokens),
        total_tokens=plus(total.total_tokens, more.total_tokens),
        reasoning_tokens=plus(total.reasoning_tokens, more.reasoning_tokens),
    )


def _check_citations(text: str, sources: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """Keep only markers for sources that were sent; return the cleaned text and the cited labels."""
    provided = {s["label"] for s in sources}
    cleaned = citations.clean_markers(text, provided)
    return cleaned, [label for label in citations.cited_labels(cleaned) if label in provided]


async def release_abandoned_streams(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
    """At startup (single process): any reply still 'streaming' was cut off by a restart."""
    async with sessionmaker() as db:
        result = await db.execute(
            update(Message)
            .where(Message.status == "streaming")
            .values(status="failed", error_code="server_restarted")
        )
        await db.commit()
        return result.rowcount or 0


BACKGROUND_TASKS: set[asyncio.Task[None]] = set()

SUMMARY_INSTRUCTIONS = (
    "You maintain the memory of a customer-support conversation. Update the summary with the new "
    "messages. Keep concrete facts the customer gave (names, order numbers, products, dates, problems, "
    "preferences) and what the assistant already answered or promised. Do not add anything that was not "
    "said. Plain text, at most 150 words."
)


async def drain_background_tasks(timeout_s: float = 10.0) -> None:
    """Give in-flight summaries a chance to finish on shutdown."""
    if BACKGROUND_TASKS:
        await asyncio.wait(list(BACKGROUND_TASKS), timeout=timeout_s)


def _outcome_code(
    status: str, error: ProviderError | None, internal_failure: bool, finish_reason: str | None = None
) -> str | None:
    """Code stored on the message. For complete replies it is a note, e.g. cut off by max_tokens."""
    if status == "complete":
        return "length_limit" if finish_reason == "length" else None
    if error is not None:
        return error.code
    if internal_failure:
        return "internal_error"
    if status == "cancelled":
        return "client_disconnected"
    return None


@dataclass(frozen=True)
class _HistoryView:
    """A history row as sent to the model: old [S#] markers removed (G25), our tags escaped (G48)."""

    role: str
    content: str
    status: str
    seq: int


def _clean_history(m: Message) -> _HistoryView:
    content = m.content
    if m.role == "assistant":
        content = citations.strip_all_markers(content)
    return _HistoryView(m.role, prompt.escape_untrusted(content), m.status, m.seq)


async def _has_placeholder_title(db: AsyncSession, conversation: Conversation) -> bool:
    """The default title, or the name of a file attached before the first message (§12.1):
    either way the first message renames the chat."""
    if conversation.title == conversations.DEFAULT_TITLE:
        return True
    match = await db.scalar(
        select(Document.id)
        .where(Document.conversation_id == conversation.id, Document.filename == conversation.title)
        .limit(1)
    )
    return match is not None


def _title_from(text: str) -> str:
    first_line = " ".join(text.split())
    return (
        first_line if len(first_line) <= TITLE_MAX_CHARS else first_line[: TITLE_MAX_CHARS - 1].rstrip() + "…"
    )


def _ms_since(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


def _log_rate_limit(headers: dict[str, str]) -> None:
    if headers:
        snapshot = {
            "remaining_tokens": headers.get("x-ratelimit-remaining-tokens"),
            "remaining_requests": headers.get("x-ratelimit-remaining-requests"),
            "reset_tokens": headers.get("x-ratelimit-reset-tokens"),
            "limit_tokens": headers.get("x-ratelimit-limit-tokens"),
        }
        log.info("provider.rate_limit", **{k: v for k, v in snapshot.items() if k != "limit_tokens"})
        # The usage dashboard shows the last values seen (single process; docs/v2-architecture.md §11.6).
        LAST_RATE_LIMIT.clear()
        LAST_RATE_LIMIT.update(snapshot, seen_at=datetime.now(UTC).isoformat())


LAST_RATE_LIMIT: dict[str, str | None] = {}
