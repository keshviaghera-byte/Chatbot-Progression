"""V6 Admin -> Operations (roadmap §37, §40.5/§40.7/§40.8; decision #93). Numbers only, never content.

Built from data the app already records:
- `llm_calls`: per task, P50/P95/P99 of time to first token, total latency and retrieval time; error, retry
  and fallback rates; tokens; estimated cost from the price table in models.toml.
- `tool_calls`: per tool, calls, failures and P50/P95/P99 latency.
- `request_metrics`: per API route, requests, 4xx/5xx and P50/P95/P99 duration (a chat reply's duration
  is the whole streamed answer).
- live state of this process: per-model quota (app/providers/routing.py), replies in progress, database
  pool, memory, uptime.

Cost per successful chat turn = the estimated cost of every LLM call in the window except evaluations
(chat steps, query rewrites, summaries, memory extraction, failed attempts) divided by the chat turns that
completed. On the free tier the real cost is 0: this is what the same traffic would cost on a paid plan.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Integer, and_, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import STATUS_LIMIT_REJECTED, LlmCall, RequestMetric, ToolCallRecord
from app.providers.registry import ModelRegistry, UnknownModelError

OK_STATUSES = ("complete", "summary")
ERROR_STATUSES = ("failed", "partial")
TOOL_FAILURES = ("timeout", "error", "unknown_tool", "invalid_args", "forbidden")


def _pcts(column: Any, name: str, *, where: Any = None) -> list[Any]:
    out = []
    for p in (50, 95, 99):
        agg = func.percentile_cont(p / 100).within_group(column)
        if where is not None:
            agg = agg.filter(where)
        out.append(cast(agg, Integer).label(f"{name}_p{p}"))
    return out


def _pct_dict(row: Any, name: str) -> dict[str, int | None]:
    return {f"p{p}": getattr(row, f"{name}_p{p}") for p in (50, 95, 99)}


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _task() -> Any:
    # Rows from before V6 have no task: their kind (chat, summary, rewrite, memory, eval) stands in.
    return func.coalesce(LlmCall.task, LlmCall.kind)


async def llm_section(db: AsyncSession, since: datetime, registry: ModelRegistry) -> dict[str, Any]:
    window = and_(LlmCall.created_at >= since, LlmCall.status != STATUS_LIMIT_REJECTED)
    task = _task().label("task")
    stmt = (
        select(
            task,
            func.count().label("calls"),
            func.count().filter(LlmCall.status.in_(OK_STATUSES)).label("ok"),
            func.count().filter(LlmCall.status.in_(ERROR_STATUSES)).label("errors"),
            func.count().filter(LlmCall.status == "cancelled").label("cancelled"),
            func.count().filter(LlmCall.attempts > 1).label("retried"),
            func.count().filter(LlmCall.route == "fallback").label("fallbacks"),
            func.coalesce(func.sum(LlmCall.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(LlmCall.output_tokens), 0).label("output_tokens"),
            *_pcts(LlmCall.ttft_ms, "ttft"),
            *_pcts(LlmCall.latency_ms, "latency", where=LlmCall.status.in_(OK_STATUSES)),
            *_pcts(LlmCall.retrieval_ms, "retrieval"),
        )
        .where(window)
        .group_by(_task())
        .order_by(func.count().desc())
    )
    tasks = [
        {
            "task": r.task,
            "calls": r.calls,
            "ok": r.ok,
            "errors": r.errors,
            "cancelled": r.cancelled,
            "error_rate": _rate(r.errors, r.calls),
            "retried": r.retried,
            "retry_rate": _rate(r.retried, r.calls),
            "fallbacks": r.fallbacks,
            "fallback_rate": _rate(r.fallbacks, r.calls),
            "input_tokens": int(r.input_tokens),
            "output_tokens": int(r.output_tokens),
            "ttft_ms": _pct_dict(r, "ttft"),
            "latency_ms": _pct_dict(r, "latency"),
            "retrieval_ms": _pct_dict(r, "retrieval"),
        }
        for r in await db.execute(stmt)
    ]

    # Cost per model (prices from models.toml). Evaluation rows only store a total: it is counted as input
    # (the cheaper side, so the estimate errs low), and evaluations are left out of the per-turn figure.
    by_model = await db.execute(
        select(
            LlmCall.model,
            LlmCall.kind,
            func.count().label("calls"),
            func.coalesce(func.sum(LlmCall.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(LlmCall.output_tokens), 0).label("output_tokens"),
            func.coalesce(
                func.sum(case((LlmCall.input_tokens.is_(None), LlmCall.total_tokens), else_=0)), 0
            ).label("untyped_tokens"),
        )
        .where(window)
        .group_by(LlmCall.model, LlmCall.kind)
    )
    models: dict[str, dict[str, Any]] = {}
    app_cost = 0.0
    unpriced_tokens = 0
    for r in by_model:
        tokens_in = int(r.input_tokens) + int(r.untyped_tokens)
        tokens_out = int(r.output_tokens)
        try:
            info = registry.get(r.model)
            cost, preview = info.cost_usd(tokens_in, tokens_out), info.preview
        except UnknownModelError:
            cost, preview = None, False
        m = models.setdefault(
            r.model,
            {
                "model": r.model,
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "preview": preview,
            },
        )
        m["calls"] += r.calls
        m["input_tokens"] += tokens_in
        m["output_tokens"] += tokens_out
        if cost is None:
            m["cost_usd"] = None
            unpriced_tokens += tokens_in + tokens_out
            continue
        if m["cost_usd"] is not None:
            m["cost_usd"] += cost
        if r.kind != "eval":
            app_cost += cost
    for m in models.values():
        if m["cost_usd"] is not None:
            m["cost_usd"] = round(m["cost_usd"], 6)

    turns_ok = await db.scalar(
        select(func.count()).where(
            LlmCall.created_at >= since, _task() == "chat", LlmCall.status == "complete"
        )
    )
    errors = await db.execute(
        select(LlmCall.error_code, func.count())
        .where(window, LlmCall.status.in_(ERROR_STATUSES), LlmCall.error_code.is_not(None))
        .group_by(LlmCall.error_code)
        .order_by(func.count().desc())
    )
    per_minute = (
        select(func.count().label("n"))
        .where(window, _task() == "chat")
        .group_by(func.date_trunc("minute", LlmCall.created_at))
        .subquery()
    )
    peak = await db.scalar(select(func.max(per_minute.c.n)))
    return {
        "tasks": tasks,
        "models": sorted(models.values(), key=lambda m: -m["calls"]),
        "errors_by_code": {code: n for code, n in errors.all()},
        "cost": {
            "currency": "USD",
            "app_cost_usd": round(app_cost, 6),
            "successful_chat_turns": turns_ok or 0,
            "cost_per_successful_turn_usd": round(app_cost / turns_ok, 6) if turns_ok else None,
            "unpriced_tokens": unpriced_tokens,
            "pricing_checked": registry.pricing_checked,
            "pricing_source": registry.pricing_source,
        },
        "peak_chat_turns_per_minute": peak or 0,
    }


async def tools_section(db: AsyncSession, since: datetime) -> list[dict[str, Any]]:
    stmt = (
        select(
            ToolCallRecord.tool,
            func.count().label("calls"),
            func.count().filter(ToolCallRecord.status.in_(TOOL_FAILURES)).label("failed"),
            *_pcts(ToolCallRecord.latency_ms, "latency"),
        )
        .where(ToolCallRecord.created_at >= since)
        .group_by(ToolCallRecord.tool)
        .order_by(func.count().desc())
    )
    return [
        {"tool": r.tool, "calls": r.calls, "failed": r.failed, "latency_ms": _pct_dict(r, "latency")}
        for r in await db.execute(stmt)
    ]


async def http_section(db: AsyncSession, since: datetime) -> dict[str, Any]:
    in_window = RequestMetric.created_at >= since
    stmt = (
        select(
            RequestMetric.method,
            RequestMetric.route,
            func.count().label("requests"),
            func.count().filter(RequestMetric.status >= 500).label("server_errors"),
            func.count()
            .filter(and_(RequestMetric.status >= 400, RequestMetric.status < 500))
            .label("client_errors"),
            *_pcts(RequestMetric.duration_ms, "duration"),
        )
        .where(in_window)
        .group_by(RequestMetric.method, RequestMetric.route)
        .order_by(func.count().desc())
        .limit(40)
    )
    routes = [
        {
            "method": r.method,
            "route": r.route,
            "requests": r.requests,
            "server_errors": r.server_errors,
            "client_errors": r.client_errors,
            "error_rate": _rate(r.server_errors, r.requests),
            "duration_ms": _pct_dict(r, "duration"),
        }
        for r in await db.execute(stmt)
    ]
    total = (
        await db.execute(
            select(
                func.count().label("requests"),
                func.count().filter(RequestMetric.status >= 500).label("server_errors"),
                *_pcts(RequestMetric.duration_ms, "duration"),
            ).where(in_window)
        )
    ).one()
    return {
        "routes": routes,
        "requests": total.requests,
        "server_errors": total.server_errors,
        "error_rate": _rate(total.server_errors, total.requests),
        "duration_ms": _pct_dict(total, "duration"),
    }


def _rss_mb() -> float | None:
    """Resident memory of this process (Linux containers)."""
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        return None
    return None


def live_section(app: Any) -> dict[str, Any]:
    state = app.state
    pool = state.db.engine.pool
    metrics = state.metrics
    return {
        "uptime_s": round(time.time() - state.started_at),
        "replies_in_progress": state.generations.total_active(),
        "db_pool": {"size": pool.size(), "checked_out": pool.checkedout(), "overflow": pool.overflow()},
        "memory_rss_mb": _rss_mb(),
        "fallback_enabled": bool(getattr(state.provider, "fallback_enabled", False)),
        "quota": state.quota.snapshot(),
        "metrics_written": getattr(metrics, "written", 0),
        "metrics_dropped": getattr(metrics, "dropped", 0),
    }


async def operations_report(db: AsyncSession, app: Any, *, hours: int) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(hours=hours)
    return {
        "hours": hours,
        "since": since.isoformat(timespec="seconds"),
        "llm": await llm_section(db, since, app.state.registry),
        "tools": await tools_section(db, since),
        "http": await http_section(db, since),
        "live": live_section(app),
    }
