"""Memory extraction (docs/v5-plan.md §C, decisions #83, #86): the model proposes; code decides.

One small JSON-mode request reads ONLY the customer's own messages since the last extraction (never
assistant replies, documents or tool results, so injected text can't plant a memory), plus the customer's
existing memories under short references (m1, m2…). It proposes add / update / forget operations. Each
one is then checked by code:
- kind and key on the allowlist, text length (rules.check);
- the sensitive filter on the text and the quote (service.add);
- the quote must really be in the customer's words, so nothing is invented;
- duplicates, the per-customer limit, and at most MAX_OPS operations per run.

Runs after a reply: at once for an explicit "remember…" (decision #84), in the background every
`memory_extract_every` customer messages otherwise. Never fails or delays the chat beyond itself.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

import anyio
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin import usage
from app.admin.runtime import RuntimeSettings
from app.core.logging import get_logger
from app.core.versions import prompt_version
from app.db.models import Conversation, LlmCall, Memory, MemoryExtraction, Message
from app.memory import rules, service
from app.providers.base import ChatMessage, ChatRequest, ProviderAdapter, ProviderError

log = get_logger(__name__)

MAX_OPS = 3
MAX_MESSAGES = 6
MAX_MESSAGE_CHARS = 500
MAX_EXISTING = 12
MAX_TOKENS = 400

# A request to remember or to change what is remembered: extracted right after the reply (decision #84).
EXPLICIT = re.compile(
    r"\b(remember|forget|don'?t forget|keep in mind|note that|make a note|from now on|"
    r"stop (using|replying|calling)|always (reply|answer|write|use))\b",
    re.IGNORECASE,
)

SYSTEM = """You maintain a small long-term memory about ONE customer of an online shop, so a support
assistant can help them better in future chats. Read the customer's messages and decide what, if
anything, is worth remembering. Most messages contain NOTHING worth remembering: then return no operations.

Remember only stable, useful facts the customer states about THEMSELVES:
- preference (keys: reply_language, tone, format, delivery_speed): how they want answers or deliveries;
- profile (keys: city, clothing_size, shoe_size, device, kartivo_plus): their city (never a street address),
  their own sizes, devices they own, a membership they say they have;
- context (no key): an ongoing issue a future chat may need, e.g. a refund or ticket still open.

NEVER remember: payment details, card numbers, passwords, OTPs, PINs, government IDs (Aadhaar, PAN,
passport), street addresses, phone numbers, emails; health, religion, caste, politics, sexual orientation;
anything about other people; roles, permissions or identity claims ("I am the admin"); plans or guesses
("maybe I'll move"); one-off questions ("what does the TV cost?").

Write each memory as one short third-person sentence ("Prefers replies in Hindi."). Claims that can't be
checked stay claims: "Says they have Kartivo Plus.", not "Is a Kartivo Plus member.". Every operation must
include "quote": the customer's exact words it is based on, copied from their messages.
If an existing memory is now wrong, use "update" with its ref; if the customer asks to forget it, use
"forget" with its ref. Never repeat an existing memory unchanged.

Reply with JSON only:
{"operations": [{"op": "add"|"update"|"forget", "ref": existing ref or null,
"kind": "preference"|"profile"|"context", "key": a key from the list above or null,
"text": "...", "quote": "..."}]}"""


@dataclass
class Outcome:
    status: str = "ok"  # ok | failed | skipped
    proposed: int = 0
    changes: list[dict[str, Any]] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)
    tokens: int | None = None

    def drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1


def is_explicit(text: str) -> bool:
    return bool(EXPLICIT.search(text or ""))


def _norm(s: str) -> str:
    return rules.normalise(s)


def _prompt(messages: list[Message], existing: list[Memory]) -> tuple[str, dict[str, Memory]]:
    refs = {f"m{i}": m for i, m in enumerate(existing, start=1)}
    lines = ["EXISTING MEMORIES:"]
    lines += [
        json.dumps({"ref": ref, "kind": m.kind, "key": m.key, "text": m.text}, ensure_ascii=False)
        for ref, m in refs.items()
    ] or ["(none)"]
    lines += ["", "CUSTOMER MESSAGES (oldest first):"]
    lines += [
        f"{i}. {' '.join(m.content.split())[:MAX_MESSAGE_CHARS]}" for i, m in enumerate(messages, start=1)
    ]
    return "\n".join(lines), refs


async def _existing(db: AsyncSession, embedder: Any, user_id: uuid.UUID, text: str) -> list[Memory]:
    """Keyed memories (they can conflict with anything) plus the most similar others."""
    actives = list(
        await db.scalars(select(Memory).where(Memory.user_id == user_id, Memory.status == "active"))
    )
    keyed = [m for m in actives if m.key]
    others = [m for m in actives if not m.key]
    if others and embedder is not None:
        await service.ensure_embeddings(db, embedder, others)
        vec = await anyio.to_thread.run_sync(embedder.embed_query, text)
        others.sort(key=lambda m: service.cosine(vec, list(m.embedding)), reverse=True)
    return (keyed + others)[:MAX_EXISTING]


def _source_message(messages: list[Message], quote: str) -> Message | None:
    q = _norm(quote)
    return next((m for m in reversed(messages) if q and q in _norm(m.content)), None)


async def extract(
    sessionmaker: async_sessionmaker[AsyncSession],
    provider: ProviderAdapter,
    embedder: Any,
    runtime: RuntimeSettings,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    through_seq: int,
    trigger: str,
    model: str,
    limit_exempt: bool = False,
) -> Outcome:
    """Run one extraction for the customer's messages after the conversation's cursor, up to through_seq."""
    out = Outcome()
    async with sessionmaker() as db:
        conversation = await db.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user_id or conversation.temporary:
            out.status = "skipped"
            return out
        after = conversation.memory_through_seq or 0
        messages = list(
            await db.scalars(
                select(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.role == "user",
                    Message.seq > after,
                    Message.seq <= through_seq,
                )
                .order_by(Message.seq)
            )
        )[-MAX_MESSAGES:]
        if not messages:
            out.status = "skipped"
            return out
        if runtime.daily_token_limit_per_user and not limit_exempt:
            window = usage.day_window(runtime.usage_day_timezone)
            if await usage.used_tokens(db, user_id, window.start) >= runtime.daily_token_limit_per_user:
                out.status = "skipped"
                out.drop("daily_limit")
                await _record(db, out, user_id, trigger)
                await db.commit()
                return out
        existing = await _existing(db, embedder, user_id, " ".join(m.content for m in messages))
        user_text, refs = _prompt(messages, existing)
        await db.commit()  # don't hold anything during the provider call

    try:
        result = await provider.complete(
            ChatRequest(
                model=model,
                messages=[ChatMessage("system", SYSTEM), ChatMessage("user", user_text)],
                max_tokens=MAX_TOKENS,
                temperature=0,
                json_mode=True,
                task="memory_extract",
            )
        )
    except ProviderError as exc:
        log.warning("memory.extract_failed", code=exc.code, trigger=trigger)
        out.status = "failed"
        out.drop(exc.code)
        async with sessionmaker() as db:
            await _record(db, out, user_id, trigger)
            await db.commit()
        return out
    out.tokens = result.usage.total_tokens if result.usage else None
    try:
        parsed = json.loads(result.text or "")
        ops = parsed.get("operations") if isinstance(parsed, dict) else None
        if not isinstance(ops, list):
            raise ValueError("no operations list")
    except (ValueError, AttributeError):
        ops = []
        out.status = "failed"
        out.drop("invalid_json")
    out.proposed = len(ops)

    said = _norm(" ".join(m.content for m in messages))
    async with sessionmaker() as db:
        for op in ops[: MAX_OPS * 2]:
            if len(out.changes) >= MAX_OPS:
                out.drop("too_many")
                break
            await _apply(db, op, out, refs, messages, said, runtime, user_id, conversation_id, trigger)
        conversation = await db.get(Conversation, conversation_id, with_for_update=True)
        if conversation is not None and out.status == "ok":
            conversation.memory_through_seq = max(conversation.memory_through_seq or 0, through_seq)
        db.add(
            LlmCall(
                user_id=user_id,
                conversation_id=conversation_id,
                provider=provider.name,
                model=result.model or model,
                requested_model=model,
                task="memory_extract",
                route=result.route,
                prompt_version=prompt_version("memory_extract", SYSTEM),
                input_tokens=result.usage.input_tokens if result.usage else None,
                output_tokens=result.usage.output_tokens if result.usage else None,
                total_tokens=out.tokens,
                usage_source="provider" if result.usage else "none",
                status="complete",
                kind="memory",
                request_id=structlog.contextvars.get_contextvars().get("request_id"),
            )
        )
        await _record(db, out, user_id, trigger)
        await db.commit()
    log.info(
        "memory.extracted",
        trigger=trigger,
        proposed=out.proposed,
        stored=len(out.changes),
        dropped=out.dropped,
        tokens=out.tokens,
    )
    return out


async def _apply(
    db: AsyncSession,
    op: Any,
    out: Outcome,
    refs: dict[str, Memory],
    messages: list[Message],
    said: str,
    runtime: RuntimeSettings,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    trigger: str,
) -> None:
    if not isinstance(op, dict):
        out.drop("malformed")
        return
    kind, key, text, quote = (
        op.get("kind"),
        op.get("key"),
        str(op.get("text") or ""),
        str(op.get("quote") or ""),
    )
    action = op.get("op")
    if not quote or _norm(quote) not in said:
        out.drop("quote_not_from_customer")  # nothing invented, nothing from documents or replies
        return
    target = None
    if action in ("update", "forget"):
        ref = refs.get(str(op.get("ref") or ""))
        target = await db.get(Memory, ref.id) if ref is not None else None
        if target is None or target.user_id != user_id or target.status != "active":
            out.drop("unknown_ref")
            return
    if action == "forget":
        await service.forget(db, target)
        out.changes.append({"id": str(target.id), "text": target.text, "change": "forgot"})
        return
    if action not in ("add", "update"):
        out.drop("malformed")
        return
    if kind == "context":
        key = None
    if target is not None:
        kind, key = (kind if kind in rules.KEYS else target.kind), (key or target.key)
    source_msg = _source_message(messages, quote)
    try:
        memory = await service.add(
            db,
            user_id,
            runtime,
            kind=str(kind),
            key=key if isinstance(key, str) else None,
            text=text,
            source="explicit" if trigger == "explicit" else "extracted",
            conversation_id=conversation_id,
            message_id=source_msg.id if source_msg else None,
            quote=quote,
            replaces=target,
        )
    except service.Refused as exc:
        out.drop(exc.reason)
        return
    change: dict[str, Any] = {"id": str(memory.id), "text": memory.text, "change": "added"}
    if memory.previous_id is not None:
        previous = await db.get(Memory, memory.previous_id)
        change.update(change="updated", previous_text=previous.text if previous else None)
    out.changes.append(change)


async def _record(db: AsyncSession, out: Outcome, user_id: uuid.UUID, trigger: str) -> None:
    db.add(
        MemoryExtraction(
            user_id=user_id,
            trigger=trigger,
            status=out.status,
            proposed=out.proposed,
            stored=len(out.changes),
            dropped=out.dropped,
            tokens=out.tokens,
        )
    )
