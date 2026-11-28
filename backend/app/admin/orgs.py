"""The single business (organization) and the ADMIN_EMAILS role sync (docs/v2-architecture.md §4.1)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.audit import record
from app.admin.ids import DEFAULT_ORG_ID
from app.admin.runtime import RuntimeSettings
from app.core.logging import get_logger
from app.db.models import AppSettings, Membership, Organization, User

log = get_logger(__name__)

__all__ = ["DEFAULT_ORG_ID", "ensure_default_org", "sync_env_admins"]


async def ensure_default_org(db: AsyncSession, seed: RuntimeSettings) -> None:
    """Idempotent: the organization row and its settings row exist afterwards (seeded from `.env`).
    Runs at app startup, and again in the test fixture after tables are emptied."""
    await db.execute(
        insert(Organization)
        .values(id=DEFAULT_ORG_ID, name=seed.business_name)
        .on_conflict_do_nothing(index_elements=[Organization.id])
    )
    await db.execute(
        insert(AppSettings)
        .values(organization_id=DEFAULT_ORG_ID, data=seed.model_dump(), version=1)
        .on_conflict_do_nothing(index_elements=[AppSettings.organization_id])
    )
    await db.commit()


async def sync_env_admins(
    db: AsyncSession, admin_emails: Iterable[str], *, only_user_id: uuid.UUID | None = None
) -> int:
    """Apply ADMIN_EMAILS: listed accounts become env admins; env admins no longer listed become
    customers. With `only_user_id`, only that user is checked (on login). Returns rows changed."""
    listed = {e.strip().lower() for e in admin_emails if e.strip()}
    stmt = select(User, Membership).join(Membership, Membership.user_id == User.id)
    if only_user_id is not None:
        stmt = stmt.where(User.id == only_user_id)
    else:
        # At startup only rows that might change: listed emails, or current env admins.
        stmt = stmt.where((Membership.role_source == "env") | (User.email.in_(listed or {""})))
    changed = 0
    for user, membership in (await db.execute(stmt)).all():
        email = user.email.lower()
        if email in listed and (membership.role, membership.role_source) != ("admin", "env"):
            membership.role, membership.role_source = "admin", "env"
            await record(db, "admin.env_sync", None, "user", user.id, {"role": "admin"})
            changed += 1
        elif email not in listed and membership.role_source == "env":
            membership.role, membership.role_source = "customer", "signup"
            await record(db, "admin.env_sync", None, "user", user.id, {"role": "customer"})
            changed += 1
    if changed:
        await db.commit()
        log.info("admin.env_sync", changed=changed)
    return changed
