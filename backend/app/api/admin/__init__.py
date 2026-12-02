"""Admin API (/api/admin/*). Every route requires the admin role (403 otherwise)."""

from fastapi import APIRouter

from app.api.admin import (
    audit,
    documents,
    eval_datasets,
    evals,
    knowledge,
    memory,
    operations,
    settings,
    techniques,
    tickets,
    tools,
    usage,
    users,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])
router.include_router(settings.router)
router.include_router(users.router)
router.include_router(audit.router)
router.include_router(usage.router)
router.include_router(documents.router)
router.include_router(knowledge.router)
router.include_router(techniques.router)
router.include_router(evals.router)
router.include_router(eval_datasets.router)
router.include_router(tickets.router)
router.include_router(tools.router)
router.include_router(memory.router)
router.include_router(operations.router)
