"""RAG techniques for admins (V3.5): what each one does and costs, its measured effect, its current value.

The values themselves are runtime settings, saved through PUT /api/admin/settings like every other
setting (validated, versioned, audited). This route only adds the explanations and what is loaded.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from app.admin.runtime import technique_config
from app.api.deps import AdminUser, AppSettings, Runtime
from app.retrieval.techniques import PRESET_LABELS, PRESETS, catalogue

router = APIRouter()


@router.get("/techniques")
async def get_techniques(
    request: Request, _: AdminUser, runtime: Runtime, settings: AppSettings
) -> dict[str, Any]:
    reranker = getattr(request.app.state, "reranker", None)
    return {
        "techniques": catalogue(),
        "current": technique_config(runtime),
        "presets": [{"key": k, "label": PRESET_LABELS[k], "values": v} for k, v in PRESETS.items()],
        "loaded": {
            # The reranker model is chosen in .env and loaded at startup; Admin can only switch it on/off.
            "reranker": getattr(reranker, "name", None),
            "reranker_configured": settings.rerank_model or None,
            "embedding_model": getattr(getattr(request.app.state, "embedder", None), "name", None),
            "rewrite_model": runtime.default_model,
        },
    }
