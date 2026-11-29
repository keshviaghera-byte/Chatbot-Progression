# syntax=docker/dockerfile:1
# Backend images, built from one multi-stage file (docs/v2-architecture.md §3.2):
#   base     python + uv + locked production dependencies (venv in /opt/venv, outside /app,
#            so mounting the source over /app in dev and tests never hides the venv)
#   models   downloads the embedding model(s) once
#   dev      base + model + dev dependencies (pytest, respx, ruff); used by the `tests` service and dev mode
#   runtime  base + model + application code; the production image (`api` service)

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
RUN useradd --create-home --uid 10001 appuser
WORKDIR /app

# Dependencies first (cached layer). The uv cache lives in a build cache mount, never in the image.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project

# ---------------------------------------------------------------------------- embedding model
# Downloaded once at build time; dev and runtime load it offline from /models (read-only).
# EMBEDDING_MODELS_BUNDLED lists every model the image carries (needed for a model switch, §8.4).
FROM base AS models
ARG EMBEDDING_MODELS_BUNDLED="BAAI/bge-small-en-v1.5"
# V3 step 5: the cross-encoder reranker (RERANK_MODEL); empty skips it.
ARG RERANK_MODEL_BUNDLED="jinaai/jina-reranker-v1-tiny-en"
RUN python -c "import sys; from fastembed import TextEmbedding; [TextEmbedding(m, cache_dir='/models') for m in sys.argv[1].split(',') if m]" "$EMBEDDING_MODELS_BUNDLED" \
    && python -c "import sys; from fastembed.rerank.cross_encoder import TextCrossEncoder; [TextCrossEncoder(m, cache_dir='/models') for m in sys.argv[1:] if m]" "$RERANK_MODEL_BUNDLED" \
    && chmod -R a+rX /models

FROM base AS base-with-models
COPY --from=models /models /models
ENV FASTEMBED_CACHE_PATH=/models \
    HF_HUB_OFFLINE=1

# ---------------------------------------------------------------------------- dev / tests
FROM base-with-models AS dev
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-install-project
# The source is normally mounted at /app (tests, dev mode); a copy keeps the image usable on its own.
COPY . .
CMD ["pytest"]

# ---------------------------------------------------------------------------- runtime
FROM base-with-models AS runtime
# Application code: owned by root and read-only for the runtime user.
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY --chmod=755 docker-entrypoint.sh ./
# Uploaded files (V2). Created here owned by appuser, so a named volume mounted on it inherits that owner.
RUN mkdir -p /data/uploads/tmp /data/uploads/knowledge_base /data/uploads/attachment \
    && chown -R appuser:appuser /data
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2).status == 200 else 1)"
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
