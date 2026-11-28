"""Expose the model allowlist and verified capabilities to the frontend (no secrets).

V2: customers (and anonymous callers) see only the models the admin allowed; admins see all of them
(docs/v2-architecture.md §5.4, §11.4).
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import OptionalUser, Registry, Runtime
from app.providers.registry import ModelInfo

router = APIRouter(prefix="/api/models", tags=["models"])


class ModelsResponse(BaseModel):
    default_model: str
    models: list[ModelInfo]


@router.get("", response_model=ModelsResponse)
async def list_models(registry: Registry, runtime: Runtime, user: OptionalUser) -> ModelsResponse:
    models = registry.all()
    if not (user and user.is_admin):
        allowed = set(runtime.allowed_models)
        models = [m for m in models if m.id in allowed]
    return ModelsResponse(default_model=runtime.default_model, models=models)
