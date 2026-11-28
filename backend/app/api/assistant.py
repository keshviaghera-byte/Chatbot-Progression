"""Public assistant information for every signed-in user (docs/v2-architecture.md §5.4)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import CurrentUser, Runtime
from app.schemas.admin import AssistantInfo

router = APIRouter(prefix="/api/assistant", tags=["assistant"])


@router.get("", response_model=AssistantInfo)
async def assistant_info(_: CurrentUser, runtime: Runtime) -> AssistantInfo:
    return AssistantInfo(
        business_name=runtime.business_name,
        welcome_message=runtime.welcome_message,
        allowed_models=runtime.allowed_models,
        customer_instructions_max_chars=runtime.customer_instructions_max_chars,
    )
