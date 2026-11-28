"""Deterministic offline embedder for tests and e2e (docs/v2-architecture.md §8.3).

A hashed bag of words: texts that share words get similar vectors, so retrieval tests still find the
passage with the matching words, without loading a model. Scores are not comparable with bge's, which
is why tests use their own relevance threshold.
"""

from __future__ import annotations

import hashlib
import math
import re

from app.db.models import EMBEDDING_DIM

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an and are as at be by can do does for from has have how i in is it my of on or our the this to "
    "was we what when where which who why will with you your".split()
)


def _bucket(word: str) -> tuple[int, float]:
    h = hashlib.blake2b(word.encode(), digest_size=8).digest()
    return int.from_bytes(h[:4], "big") % EMBEDDING_DIM, 1.0 if h[4] & 1 else -1.0


class FakeEmbedder:
    DEFAULT_NAME = "fake-hash-384"
    dim = EMBEDDING_DIM

    def __init__(self, name: str = DEFAULT_NAME) -> None:
        # Tests switch between fake "models" by name (§8.4); the vectors are the same for every name.
        self.name = name

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for word in _WORD.findall(text.lower()):
            if word in _STOP:
                continue
            idx, sign = _bucket(word)
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0:
            vec[0], norm = 1.0, 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)

    def count_tokens(self, text: str) -> int:
        return len(re.findall(r"\w+|[^\w\s]", text))
