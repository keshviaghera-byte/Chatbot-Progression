"""V6 Admin -> Operations (app/admin/operations.py). Numbers only, never conversation content."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request

from app.admin.operations import operations_report
from app.api.deps import AdminUser, DbSession

router = APIRouter()


@router.get("/operations")
async def operations(
    request: Request,
    _: AdminUser,
    db: DbSession,
    hours: Annotated[int, Query(ge=1, le=24 * 30)] = 24,
) -> dict[str, Any]:
    # Rows buffered in the last few seconds are included, so a fresh page shows the latest requests.
    if request.app.state.metrics is not None:
        await request.app.state.metrics.flush()
    return await operations_report(db, request.app, hours=hours)
