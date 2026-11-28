"""Audit log: who did what in the admin area (docs/v2-architecture.md §11.8).

Rows are added to the caller's session and committed together with the change they describe, so an
action and its audit entry succeed or fail together. Never put document text or customer content in
`details`.
"""

from __future__ import annotations

import uuid
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.ids import DEFAULT_ORG_ID
from app.db.models import AuditEvent


async def record(
    db: AsyncSession,
    action: str,
    actor_user_id: uuid.UUID | None,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditEvent(
            organization_id=DEFAULT_ORG_ID,
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            details=details or {},
            request_id=structlog.contextvars.get_contextvars().get("request_id"),
        )
    )
