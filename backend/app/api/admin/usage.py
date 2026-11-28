"""Usage dashboard data (docs/v2-architecture.md §11.6). Numbers only, never conversation content."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from app.admin import usage
from app.api.deps import AdminUser, DbSession, Registry, Runtime
from app.chat.service import LAST_RATE_LIMIT
from app.schemas.admin import UsageReport

router = APIRouter()


@router.get("/usage", response_model=UsageReport)
async def usage_report(
    _: AdminUser,
    db: DbSession,
    runtime: Runtime,
    registry: Registry,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    group_by: Literal["day", "model", "user"] = "day",
) -> UsageReport:
    tz = runtime.usage_day_timezone
    start, end = usage.parse_range(start, end, tz)
    report = await usage.usage_report(db, start=start, end=end, timezone=tz, group_by=group_by)
    window = usage.day_window(tz)
    default = registry.get(runtime.default_model)
    return UsageReport(
        **report,
        daily_limit={
            "limit_per_user": runtime.daily_token_limit_per_user,
            "today_started_at": window.start.isoformat(),
            "resets_at": window.resets_at.isoformat(),
        },
        free_tier={
            "model": default.id,
            "tokens_per_minute": default.tokens_per_minute,
            "last_seen": dict(LAST_RATE_LIMIT) or None,
        },
    )
