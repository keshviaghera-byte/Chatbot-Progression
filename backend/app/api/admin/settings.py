"""Runtime settings for admins (docs/v2-architecture.md §11.4): validated, versioned, audited."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Request

from app.admin.audit import record
from app.admin.runtime import RuntimeSettingsStore, SettingsConflict, budget_preview, problems
from app.api.deps import AdminUser, DbSession, Registry, Runtime
from app.core.errors import AppError
from app.schemas.admin import BudgetPreviewOut, SettingsIn, SettingsOut

router = APIRouter()

# Long free-text fields: the audit log records that they changed, not their contents.
_LONG_TEXT = {"instructions", "welcome_message", "support_contact"}


def _out(store: RuntimeSettingsStore, registry) -> SettingsOut:
    rs = store.current
    return SettingsOut(
        version=store.version,
        settings=rs,
        problems=problems(rs, registry),
        budget=BudgetPreviewOut(**asdict(budget_preview(rs, registry))),
    )


@router.get("/settings", response_model=SettingsOut)
async def get_settings(
    request: Request, _: AdminUser, __: Runtime, db: DbSession, registry: Registry
) -> SettingsOut:
    store: RuntimeSettingsStore = request.app.state.runtime
    await store.load(db)  # always fresh for the editor
    return _out(store, registry)


@router.put("/settings", response_model=SettingsOut)
async def put_settings(
    body: SettingsIn, request: Request, admin: AdminUser, db: DbSession, registry: Registry
) -> SettingsOut:
    store: RuntimeSettingsStore = request.app.state.runtime
    new = body.settings
    found = problems(new, registry)
    if found:
        raise AppError(
            "invalid_settings",
            "These settings don't fit together. See the details for each field.",
            status_code=422,
            details={"problems": found},
        )
    await store.load(db)
    before = store.current.model_dump()
    try:
        version = await store.save(db, new, expected_version=body.version, actor_id=admin.id)
    except SettingsConflict:
        await db.rollback()
        raise AppError(
            "settings_conflict",
            "Someone else saved the settings meanwhile. Reload to see their changes.",
            status_code=409,
            retryable=True,
        ) from None
    after = new.model_dump()
    changed = {k for k in after if after[k] != before.get(k)}
    await record(
        db,
        "settings.update",
        admin.id,
        "settings",
        None,
        {
            "changed": sorted(changed),
            "before": {k: before.get(k) for k in changed - _LONG_TEXT},
            "after": {k: after[k] for k in changed - _LONG_TEXT},
        },
    )
    await db.commit()
    store.applied(new, version)
    return _out(store, registry)


@router.post("/settings/preview", response_model=SettingsOut)
async def preview_settings(body: SettingsIn, _: AdminUser, registry: Registry) -> SettingsOut:
    """Validate a draft and compute its budget bar without saving (the settings page's live preview)."""
    return SettingsOut(
        version=body.version,
        settings=body.settings,
        problems=problems(body.settings, registry),
        budget=BudgetPreviewOut(**asdict(budget_preview(body.settings, registry))),
    )
