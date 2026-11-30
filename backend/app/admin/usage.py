"""Usage: the per-user daily token limit and the admin usage dashboard (docs/v2-architecture.md §10.1, §11.6).

Everything is computed from `llm_calls`, never from message content.

How tokens are counted for a call:
- the provider's `total_tokens` when it reported usage;
- otherwise, for a reply that streamed some text before it was stopped or broke (`partial`, `cancelled`),
  an estimate: the estimated input plus the reply's token estimate (the provider still charged for it);
- otherwise 0 (a request that failed before any output was not charged).
Rows with status `rejected` are requests refused locally by the daily limit: no tokens, no provider call.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import Date, Integer, and_, case, cast, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.runtime import RuntimeSettings
from app.core.errors import AppError
from app.db.models import STATUS_LIMIT_REJECTED, LlmCall, Message, User

GroupBy = Literal["day", "model", "user"]
MAX_RANGE_DAYS = 366


@dataclass(frozen=True)
class DayWindow:
    start: datetime  # UTC, inclusive
    resets_at: datetime  # UTC, the next local midnight


def day_window(timezone: str, now: datetime | None = None) -> DayWindow:
    """Today's window in the admin's time zone (`usage_day_timezone`), expressed in UTC."""
    tz = ZoneInfo(timezone)
    local_now = (now or datetime.now(UTC)).astimezone(tz)
    start_local = datetime.combine(local_now.date(), time.min, tzinfo=tz)
    next_local = datetime.combine(local_now.date() + timedelta(days=1), time.min, tzinfo=tz)
    return DayWindow(start=start_local.astimezone(UTC), resets_at=next_local.astimezone(UTC))


def _tokens_expr():
    """Tokens charged for one llm_calls row (see the module docstring)."""
    return func.coalesce(
        LlmCall.total_tokens,
        case(
            (
                LlmCall.status.in_(("partial", "cancelled")),
                func.coalesce(LlmCall.estimated_input_tokens, 0) + func.coalesce(Message.token_estimate, 0),
            ),
            else_=0,
        ),
    )


async def used_tokens(db: AsyncSession, user_id: uuid.UUID, since: datetime) -> int:
    stmt = (
        select(func.coalesce(func.sum(_tokens_expr()), 0))
        .select_from(LlmCall)
        .outerjoin(Message, Message.id == LlmCall.message_id)
        # Evaluation runs (V3.5) are an admin's deliberate spend, shown on their own: not a chat limit.
        .where(LlmCall.user_id == user_id, LlmCall.created_at >= since, LlmCall.kind != "eval")
    )
    return int(await db.scalar(stmt) or 0)


async def check_daily_limit(
    db: AsyncSession,
    runtime: RuntimeSettings,
    *,
    user_id: uuid.UUID,
    exempt: bool,
    estimated_request_tokens: int,
    conversation_id: uuid.UUID | None,
    model: str,
    provider: str,
) -> None:
    """Refuse a request that would take the user past today's limit (idea A). Runs before anything is
    saved or sent to the provider. Admins are exempt; a limit of 0 means no limit."""
    limit = runtime.daily_token_limit_per_user
    if exempt or limit <= 0:
        return
    window = day_window(runtime.usage_day_timezone)
    used = await used_tokens(db, user_id, window.start)
    if used + estimated_request_tokens <= limit:
        return
    # Record the refusal (shown as "limit hits" on the dashboard) in its own transaction.
    db.add(
        LlmCall(
            user_id=user_id,
            conversation_id=conversation_id,
            provider=provider,
            model=model,
            estimated_input_tokens=estimated_request_tokens,
            usage_source="none",
            attempts=0,
            status=STATUS_LIMIT_REJECTED,
            error_code="daily_limit_reached",
            kind="chat",
        )
    )
    await db.commit()
    local_reset = window.resets_at.astimezone(ZoneInfo(runtime.usage_day_timezone))
    raise AppError(
        "daily_limit_reached",
        f"You've reached today's usage limit. It resets at {local_reset:%H:%M} "
        f"({runtime.usage_day_timezone}).",
        status_code=429,
        retryable=True,
        headers={"Retry-After": str(max(1, int((window.resets_at - datetime.now(UTC)).total_seconds())))},
        details={"resets_at": window.resets_at.isoformat(), "limit": limit, "used": used},
    )


# ------------------------------------------------------------------------ dashboard


def _metrics() -> list[Any]:
    answered = LlmCall.status != STATUS_LIMIT_REJECTED
    return [
        func.count().filter(answered).label("requests"),
        func.coalesce(func.sum(LlmCall.input_tokens), 0).label("input_tokens"),
        func.coalesce(func.sum(LlmCall.output_tokens), 0).label("output_tokens"),
        func.coalesce(func.sum(_tokens_expr()), 0).label("total_tokens"),
        func.count().filter(LlmCall.status.in_(("failed", "partial"))).label("errors"),
        func.count().filter(LlmCall.status == "cancelled").label("cancelled"),
        func.count().filter(LlmCall.status == STATUS_LIMIT_REJECTED).label("limit_hits"),
        cast(func.avg(LlmCall.latency_ms).filter(answered), Integer).label("avg_latency_ms"),
        cast(func.percentile_cont(0.95).within_group(LlmCall.latency_ms).filter(answered), Integer).label(
            "p95_latency_ms"
        ),
        cast(func.avg(LlmCall.ttft_ms), Integer).label("avg_ttft_ms"),
    ]


def _row(r: Any) -> dict[str, Any]:
    return {
        "requests": r.requests,
        "input_tokens": int(r.input_tokens),
        "output_tokens": int(r.output_tokens),
        "total_tokens": int(r.total_tokens),
        "errors": r.errors,
        "cancelled": r.cancelled,
        "limit_hits": r.limit_hits,
        "avg_latency_ms": r.avg_latency_ms,
        "p95_latency_ms": r.p95_latency_ms,
        "avg_ttft_ms": r.avg_ttft_ms,
    }


def parse_range(start: date | None, end: date | None, timezone: str) -> tuple[date, date]:
    today = datetime.now(ZoneInfo(timezone)).date()
    end = end or today
    start = start or end - timedelta(days=29)
    if start > end:
        raise AppError("validation_error", "`from` must not be after `to`.", status_code=422)
    if (end - start).days >= MAX_RANGE_DAYS:
        raise AppError(
            "validation_error", f"The range can be at most {MAX_RANGE_DAYS} days.", status_code=422
        )
    return start, end


async def usage_report(
    db: AsyncSession, *, start: date, end: date, timezone: str, group_by: GroupBy
) -> dict[str, Any]:
    tz = ZoneInfo(timezone)
    lo = datetime.combine(start, time.min, tzinfo=tz).astimezone(UTC)
    hi = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz).astimezone(UTC)
    in_range = and_(LlmCall.created_at >= lo, LlmCall.created_at < hi)
    base = select(*_metrics()).select_from(LlmCall).outerjoin(Message, Message.id == LlmCall.message_id)

    if group_by == "day":
        key = cast(func.timezone(literal(timezone), LlmCall.created_at), Date).label("key")
        stmt = base.add_columns(key).where(in_range).group_by(key).order_by(key)
        rows = [
            {"key": r.key.isoformat(), "label": r.key.isoformat(), **_row(r)} for r in await db.execute(stmt)
        ]
    elif group_by == "model":
        stmt = base.add_columns(LlmCall.model.label("key")).where(in_range).group_by(LlmCall.model)
        rows = [{"key": r.key, "label": r.key, **_row(r)} for r in await db.execute(stmt)]
        rows.sort(key=lambda r: r["total_tokens"], reverse=True)
    else:
        stmt = (
            base.add_columns(LlmCall.user_id.label("key"), User.email.label("label"))
            .outerjoin(User, User.id == LlmCall.user_id)
            .where(in_range)
            .group_by(LlmCall.user_id, User.email)
        )
        rows = [{"key": str(r.key), "label": r.label, **_row(r)} for r in await db.execute(stmt)]
        rows.sort(key=lambda r: r["total_tokens"], reverse=True)

    totals = (await db.execute(base.where(in_range))).one()
    codes = await db.execute(
        select(LlmCall.error_code, func.count())
        .where(in_range, LlmCall.status.in_(("failed", "partial")), LlmCall.error_code.is_not(None))
        .group_by(LlmCall.error_code)
    )
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "timezone": timezone,
        "group_by": group_by,
        "totals": {**_row(totals), "errors_by_code": dict(codes.all())},
        "rows": rows,
    }
