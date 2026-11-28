"""Text embeddings (docs/v2-architecture.md §8): one small interface, a real and a fake implementation."""

from __future__ import annotations

from app.core.config import Settings
from app.embeddings.base import Embedder


def build_embedder(settings: Settings, model: str | None = None) -> Embedder:
    """The configured embedder. Raises if the real model can't be loaded (offline, missing files)."""
    if settings.embedder == "fake":
        from app.embeddings.fake import FakeEmbedder

        return FakeEmbedder()
    from app.embeddings.fastembed_impl import FastEmbedEmbedder

    return FastEmbedEmbedder(
        model or settings.embedding_model,
        cache_dir=settings.fastembed_cache_path,
        threads=settings.embedding_threads,
    )
