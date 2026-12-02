"""FastAPI application factory.

Run in Docker: scripts/dev.ps1 up (or dev for hot reload).
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
from fastapi import FastAPI

from app.admin.ids import DEFAULT_ORG_ID
from app.admin.orgs import ensure_default_org, sync_env_admins
from app.admin.runtime import RuntimeSettingsStore
from app.api import admin, assistant, attachments, auth, chat, conversations, health, memory, models
from app.chat.service import drain_background_tasks, release_abandoned_streams
from app.core.config import Settings, get_settings
from app.core.csrf import OriginCheckMiddleware
from app.core.errors import install_error_handlers
from app.core.generations import GenerationRegistry
from app.core.logging import configure_logging, get_logger
from app.core.metrics import MetricsRecorder
from app.core.middleware import RequestContextMiddleware
from app.core.prodcheck import enforce as enforce_production_checks
from app.core.ratelimit import RateLimiter
from app.db.session import Database
from app.documents.storage import Storage
from app.embeddings import build_embedder
from app.ingestion.model_switch import ModelSwitcher
from app.ingestion.runner import IngestionRunner
from app.providers.base import ProviderAdapter
from app.providers.registry import ModelRegistry, build_provider
from app.providers.routing import QuotaTracker, RoutedProvider

log = get_logger(__name__)


async def _startup_db(app: FastAPI, settings: Settings) -> None:
    """Database work at startup. The DB may be down: /health/ready reports it, and the runtime
    settings fall back to their `.env` seeds until it is back."""
    sessionmaker = app.state.db.sessionmaker
    try:
        released = await release_abandoned_streams(sessionmaker)
        if released:
            log.warning("chat.abandoned_streams_released", count=released)
        async with sessionmaker() as db:
            await ensure_default_org(db, app.state.runtime.seed)
            await sync_env_admins(db, settings.admin_email_set)
            await app.state.runtime.load(db)
    except Exception as exc:
        log.warning("startup.db_unavailable", error_type=type(exc).__name__)
        await app.state.runtime.ensure_loaded(sessionmaker)  # starts the retry backoff


async def _load_embedder(settings: Settings, model: str):
    """Load the embedding model once (offline, from the image). On failure the app still serves chat;
    /health/ready reports it, retrieval answers `retrieval_unavailable` and ingestion waits."""
    try:
        return await anyio.to_thread.run_sync(build_embedder, settings, model)
    except Exception as exc:
        log.error("embedder.load_failed", error_type=type(exc).__name__, model=model)
        return None


async def _load_reranker(settings: Settings):
    """Load the cross-encoder once (offline, from the image). Off when RERANK_MODEL is empty; on failure
    chat keeps working in search order (V3 step 5)."""
    if not settings.rerank_model:
        return None
    from app.retrieval.rerank import CrossEncoderReranker

    try:
        return await anyio.to_thread.run_sync(
            lambda: CrossEncoderReranker(
                settings.rerank_model,
                cache_dir=settings.fastembed_cache_path,
                threads=settings.rerank_threads_effective,
                max_chars=settings.rerank_max_chars,
                concurrency=settings.rerank_concurrency,
            )
        )
    except Exception as exc:
        log.error("reranker.load_failed", error_type=type(exc).__name__, model=settings.rerank_model)
        return None


def create_app(settings: Settings | None = None, provider: ProviderAdapter | None = None) -> FastAPI:
    """Build the app. Tests may inject `settings` and a ready-made `provider`."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    enforce_production_checks(settings)  # V6: only with PRODUCTION_CHECKS=true (docker-compose.prod.yml)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = Database(settings)
        app.state.started_at = time.time()
        await _startup_db(app, settings)
        # V6: request latency per route, written in batches (decision #93).
        app.state.metrics = MetricsRecorder(
            app.state.db.sessionmaker, retention_days=settings.metrics_retention_days
        )
        app.state.metrics.start()
        inner = provider if provider is not None else build_provider(settings)
        # V6: routing, fallback and quota tracking around the provider (decision #92).
        app.state.provider = (
            RoutedProvider(
                inner,
                app.state.registry,
                quota=app.state.quota,
                fallback_enabled=settings.model_fallback_enabled,
            )
            if inner is not None
            else None
        )
        if app.state.provider is None:
            log.warning("provider.not_configured", provider=settings.provider)
        # The active model is stored with the settings once a switch has happened (§8.4).
        active_model = app.state.runtime.current.embedding_model_active or settings.embedding_model
        app.state.embedder = await _load_embedder(settings, active_model)
        app.state.reranker = await _load_reranker(settings)
        runner = IngestionRunner(
            settings=settings,
            sessionmaker=app.state.db.sessionmaker,
            storage=app.state.storage,
            embedder=app.state.embedder,
        )
        app.state.runner = runner
        app.state.ingest_wakeup = runner.wakeup
        app.state.is_outdated = runner.is_outdated
        switcher = ModelSwitcher(app)
        app.state.model_switch = switcher
        runner.after_job = switcher.maybe_finish
        await switcher.resume()
        await runner.start()
        log.info(
            "app.started",
            env=settings.env,
            provider=getattr(app.state.provider, "name", None),
            default_model=app.state.runtime.current.default_model,
            embedder=getattr(app.state.embedder, "name", None),
            reranker=getattr(app.state.reranker, "name", None),
            ingestion=runner.state,
        )
        try:
            yield
        finally:
            await runner.stop()
            await drain_background_tasks()
            await app.state.metrics.stop()
            if app.state.provider is not None:
                await app.state.provider.aclose()
            await app.state.db.dispose()

    app = FastAPI(title="AI Business Assistant", version="0.2.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.registry = ModelRegistry.load(default_override=settings.default_model)
    app.state.runtime = RuntimeSettingsStore(settings, app.state.registry, DEFAULT_ORG_ID)
    app.state.generations = GenerationRegistry()
    app.state.quota = QuotaTracker()
    app.state.metrics = None
    app.state.started_at = time.time()
    app.state.provider = None
    app.state.embedder = None
    app.state.model_switch = None
    app.state.runner = None
    app.state.login_limiter = RateLimiter(settings.login_rate_per_minute, 60)
    app.state.register_limiter = RateLimiter(settings.register_rate_per_minute, 60)
    app.state.chat_limiter = RateLimiter(settings.chat_rate_per_minute, 60)
    app.state.upload_limiter_admin = RateLimiter(settings.upload_rate_per_minute_admin, 60)
    app.state.upload_limiter_customer = RateLimiter(settings.upload_rate_per_minute_customer, 60)
    app.state.storage = Storage(settings.storage_dir, settings.uploads_min_free_mb)
    app.state.playground_limiter = RateLimiter(settings.search_playground_rate_per_minute, 60)

    # Added last = outermost: request IDs exist even for CSRF rejections.
    app.add_middleware(OriginCheckMiddleware, allowed_origins=settings.allowed_origin_set)
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)
    for router in (
        health.router,
        models.router,
        auth.router,
        assistant.router,
        conversations.router,
        chat.router,
        attachments.router,
        memory.router,
        admin.router,
    ):
        app.include_router(router)
    return app


app = create_app()
