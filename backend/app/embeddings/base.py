"""Embedder interface (docs/v2-architecture.md §8.1). Vectors are L2-normalised, so cosine = dot product."""

from __future__ import annotations

from typing import Protocol


class Embedder(Protocol):
    name: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Vectors for stored passages (CPU work: call from a thread)."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """Vector for a search question (adds the model's query instruction, if any)."""
        ...

    def count_tokens(self, text: str) -> int:
        """Tokens as the embedding model counts them, without truncation (used for chunk sizes)."""
        ...
