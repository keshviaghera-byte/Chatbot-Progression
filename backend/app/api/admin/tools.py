"""Admin -> Tools (V4 step 6): what each tool does and costs, its recent calls, the call log, demo data.

Switching tools on or off is a normal settings save (`tools_enabled`, `disabled_tools`), so it is
validated, versioned and audited like every other setting. Loading demo data is audited here.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.admin.audit import record
from app.api.deps import AdminUser, DbSession, Runtime
from app.core.errors import AppError
from app.db.models import TOOL_CALL_STATUSES, ToolCallRecord, User
from app.retrieval.masking import mask
from app.tools.base import Tool, label_for, spec_tokens
from app.tools.demo_data import load_orders, load_products
from app.tools.registry import ALL_TOOLS, BY_NAME

router = APIRouter()

STATS_DAYS = 7


class ToolStats(BaseModel):
    calls: int = 0
    ok: int = 0
    problems: int = 0  # invalid arguments, not allowed, timeouts, errors, skipped
    awaiting: int = 0
    confirmed: int = 0
    rejected: int = 0
    avg_latency_ms: int | None = None


class ToolOut(BaseModel):
    name: str
    title: str
    description: str  # what the model reads
    effect: str
    needs_confirmation: bool
    audience: str
    timeout_s: float
    schema_tokens: int
    enabled: bool
    stats: ToolStats


class ToolsOut(BaseModel):
    tools_enabled: bool
    stats_days: int
    # What the switched-on tools add to every AI request while tools are on (estimate, decision #73).
    request_tokens: int
    tools: list[ToolOut]


def _schema_tokens(tool: Tool) -> int:
    return spec_tokens([tool.spec()])


@router.get("/tools", response_model=ToolsOut)
async def list_tools(_: AdminUser, db: DbSession, runtime: Runtime) -> ToolsOut:
    since = datetime.now(UTC) - timedelta(days=STATS_DAYS)
    rows = (
        await db.execute(
            select(
                ToolCallRecord.tool,
                ToolCallRecord.status,
                func.count(),
                func.avg(ToolCallRecord.latency_ms),
            )
            .where(ToolCallRecord.created_at >= since)
            .group_by(ToolCallRecord.tool, ToolCallRecord.status)
        )
    ).all()
    stats: dict[str, ToolStats] = {}
    latency: dict[str, list[tuple[int, float]]] = {}
    for tool, status, count, avg in rows:
        s = stats.setdefault(tool, ToolStats())
        s.calls += count
        if status == "ok":
            s.ok += count
        elif status == "awaiting_confirmation":
            s.awaiting += count
        elif status in ("confirmed", "rejected"):
            setattr(s, status, getattr(s, status) + count)
        else:
            s.problems += count
        if avg is not None:
            latency.setdefault(tool, []).append((count, float(avg)))
    for tool, parts in latency.items():
        total = sum(c for c, _ in parts)
        stats[tool].avg_latency_ms = round(sum(c * a for c, a in parts) / total) if total else None

    off = set(runtime.disabled_tools)
    enabled = [t for t in ALL_TOOLS if t.name not in off]
    return ToolsOut(
        tools_enabled=runtime.tools_enabled,
        stats_days=STATS_DAYS,
        request_tokens=spec_tokens([t.spec() for t in enabled]) if runtime.tools_enabled else 0,
        tools=[
            ToolOut(
                name=t.name,
                title=t.title or t.name,
                description=t.description,
                effect=t.effect,
                needs_confirmation=t.effect != "read",
                audience=t.audience,
                timeout_s=t.timeout_s,
                schema_tokens=_schema_tokens(t),
                enabled=t.name not in off,
                stats=stats.get(t.name, ToolStats()),
            )
            for t in ALL_TOOLS
        ],
    )


# ---------------------------------------------------------------- call log


class ToolCallOut(BaseModel):
    id: uuid.UUID
    created_at: datetime
    tool: str
    label: str
    status: str
    step: int
    user_email: str | None
    conversation_id: uuid.UUID
    # Masked like the knowledge-gap log (emails, phone and long numbers, links): no raw customer data.
    arguments: dict[str, Any]
    error: str | None
    latency_ms: int | None


class ToolCallList(BaseModel):
    items: list[ToolCallOut]
    next_cursor: str | None


def _masked(value: Any) -> Any:
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {k: _masked(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(v) for v in value[:20]]
    return value


def _encode(ts: datetime, rid: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(f"{ts.isoformat()}|{rid}".encode()).decode()


def _decode(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        ts, rid = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        return datetime.fromisoformat(ts), uuid.UUID(rid)
    except (ValueError, UnicodeDecodeError):
        raise AppError("validation_error", "Invalid cursor.", status_code=422) from None


@router.get("/tool-calls", response_model=ToolCallList)
async def list_tool_calls(
    _: AdminUser,
    db: DbSession,
    tool: Annotated[str | None, Query(max_length=64)] = None,
    status: Annotated[str | None, Query(max_length=24)] = None,
    user: Annotated[str | None, Query(max_length=320, description="Account email")] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ToolCallList:
    if status and status not in TOOL_CALL_STATUSES:
        raise AppError("validation_error", "Unknown status.", status_code=422)
    stmt = (
        select(ToolCallRecord, User.email)
        .outerjoin(User, User.id == ToolCallRecord.user_id)
        .order_by(ToolCallRecord.created_at.desc(), ToolCallRecord.id.desc())
        .limit(limit + 1)
    )
    if tool:
        stmt = stmt.where(ToolCallRecord.tool == tool)
    if status:
        stmt = stmt.where(ToolCallRecord.status == status)
    if user:
        stmt = stmt.where(User.email == user.strip())
    if cursor:
        ts, rid = _decode(cursor)
        stmt = stmt.where(
            (ToolCallRecord.created_at < ts) | ((ToolCallRecord.created_at == ts) & (ToolCallRecord.id < rid))
        )
    rows = (await db.execute(stmt)).all()
    items = [
        ToolCallOut(
            id=r.id,
            created_at=r.created_at,
            tool=r.tool,
            label=mask(label_for(BY_NAME, r.tool, r.arguments)),
            status=r.status,
            step=r.step,
            user_email=email,
            conversation_id=r.conversation_id,
            arguments=_masked(r.arguments),
            error=r.error,
            latency_ms=r.latency_ms,
        )
        for r, email in rows[:limit]
    ]
    last = rows[limit - 1][0] if len(rows) > limit else None
    return ToolCallList(items=items, next_cursor=_encode(last.created_at, last.id) if last else None)


# ---------------------------------------------------------------- demo data (plan §E, owner decision 2)


class DemoOrdersIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class DemoDataOut(BaseModel):
    products: int
    orders: list[str] = []
    email: str | None = None


@router.post("/demo-data/products", response_model=DemoDataOut)
async def load_demo_products(admin: AdminUser, db: DbSession) -> DemoDataOut:
    n = await load_products(db)  # commits
    await record(db, "demo_data.products", admin.id, details={"products": n})
    await db.commit()
    return DemoDataOut(products=n)


@router.post("/demo-data/orders", response_model=DemoDataOut)
async def load_demo_orders(body: DemoOrdersIn, admin: AdminUser, db: DbSession) -> DemoDataOut:
    """Give an existing account the demo orders (and make sure the demo products exist)."""
    user = await db.scalar(select(User).where(User.email == body.email.strip()))
    if user is None:
        raise AppError("not_found", "No account with this email.", status_code=404)
    n = await load_products(db)
    numbers = await load_orders(db, user.id)
    await record(db, "demo_data.orders", admin.id, "user", user.id, details={"orders": len(numbers)})
    await db.commit()
    return DemoDataOut(products=n, orders=numbers, email=user.email)
