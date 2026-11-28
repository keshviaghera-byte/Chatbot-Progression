"""Public assistant information for every signed-in user (docs/v2-architecture.md §5.4)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import AppSettings, CurrentUser, Runtime
from app.schemas.admin import AssistantInfo

router = APIRouter(prefix="/api/assistant", tags=["assistant"])


@router.get("", response_model=AssistantInfo)
async def assistant_info(_: CurrentUser, runtime: Runtime, settings: AppSettings) -> AssistantInfo:
    return AssistantInfo(
        business_name=runtime.business_name,
        welcome_message=runtime.welcome_message,
        allowed_models=runtime.allowed_models,
        customer_instructions_max_chars=runtime.customer_instructions_max_chars,
        # For the browser-side checks and the "waiting for your file" hold (§7.4, §12.1).
        attachment_max_bytes=settings.att_max_file_mb * 1024 * 1024,
        attachment_wait_max_s=settings.attachment_wait_max_s,
        source_url=settings.source_url,
    )
