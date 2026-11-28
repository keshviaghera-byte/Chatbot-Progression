"""Runtime settings for admins (docs/v2-architecture.md §11.4): validated, versioned, audited."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field

from app.admin.audit import record
from app.admin.runtime import (
    RuntimeSettings,
    RuntimeSettingsStore,
    SettingsConflict,
    budget_preview,
    problems,
)
from app.api.deps import AdminUser, DbSession, Registry, Runtime
from app.core.errors import AppError
from app.schemas.admin import BudgetPreviewOut, SettingsIn, SettingsOut

router = APIRouter()

# Long free-text fields: the audit log records that they changed, not their contents.
_LONG_TEXT = {"instructions", "welcome_message", "support_contact"}


_SERVER_OWNED = ("embedding_model_active", "embedding_model_target")


def _keep_server_owned(new: RuntimeSettings, store: RuntimeSettingsStore) -> RuntimeSettings:
    """The embedding-model fields change only through the switch endpoints (§8.4), never by a save."""
    return new.model_copy(update={k: getattr(store.current, k) for k in _SERVER_OWNED})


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
    await store.load(db)
    new = _keep_server_owned(body.settings, store)
    found = problems(new, registry)
    if found:
        raise AppError(
            "invalid_settings",
            "These settings don't fit together. See the details for each field.",
            status_code=422,
            details={"problems": found},
        )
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


# ------------------------------------------------------------------ embedding model (§8.4)


class EmbeddingModelIn(BaseModel):
    model: str = Field(min_length=1, max_length=200)


class SwitchProgressOut(BaseModel):
    total: int
    done: int
    failed: int
    retrying: int


class EmbeddingStatusOut(BaseModel):
    active: str | None
    target: str | None
    bundled: list[str]
    target_loaded: bool
    progress: SwitchProgressOut | None


def _switcher(request: Request):
    switcher = request.app.state.model_switch
    if switcher is None:
        raise AppError(
            "model_not_available", "Embeddings are not available.", status_code=503, retryable=True
        )
    return switcher


@router.get("/settings/embedding-model", response_model=EmbeddingStatusOut)
async def embedding_status(request: Request, _: AdminUser, db: DbSession) -> EmbeddingStatusOut:
    return EmbeddingStatusOut(**await _switcher(request).status(db))


@router.post(
    "/settings/embedding-model", response_model=EmbeddingStatusOut, status_code=status.HTTP_202_ACCEPTED
)
async def start_switch(
    body: EmbeddingModelIn, request: Request, admin: AdminUser, db: DbSession
) -> EmbeddingStatusOut:
    switcher = _switcher(request)
    await switcher.start(db, body.model, admin.id)
    return EmbeddingStatusOut(**await switcher.status(db))


@router.post("/settings/embedding-model/cancel", response_model=EmbeddingStatusOut)
async def cancel_switch(request: Request, admin: AdminUser, db: DbSession) -> EmbeddingStatusOut:
    switcher = _switcher(request)
    await switcher.cancel(db, admin.id)
    return EmbeddingStatusOut(**await switcher.status(db))


@router.post("/settings/embedding-model/retry", response_model=EmbeddingStatusOut)
async def retry_switch(request: Request, _: AdminUser, db: DbSession) -> EmbeddingStatusOut:
    switcher = _switcher(request)
    await switcher.retry_failed(db)
    return EmbeddingStatusOut(**await switcher.status(db))
