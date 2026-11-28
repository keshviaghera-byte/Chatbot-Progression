"""bge-small-en-v1.5 through fastembed (ONNX, CPU), loaded offline (docs/v2-architecture.md §8.2).

Verified in docs/v2-preflight.md:
- fastembed's `query_embed` does NOT add bge's query instruction, so `embed_query` adds it itself;
- the model folder's `tokenizer.json`, with truncation off, counts beyond 512 tokens.
"""

from __future__ import annotations

import glob
import os

from fastembed import TextEmbedding
from tokenizers import Tokenizer

from app.db.models import EMBEDDING_DIM

BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class FastEmbedEmbedder:
    dim = EMBEDDING_DIM

    def __init__(self, model: str, *, cache_dir: str, threads: int = 2) -> None:
        self.name = model
        self._model = TextEmbedding(model, cache_dir=cache_dir, threads=threads, local_files_only=True)
        self._prefix = BGE_QUERY_PREFIX if "bge" in model.lower() else ""
        self._tokenizer = self._load_tokenizer(model, cache_dir)
        probe = next(iter(self._model.embed(["probe"])))
        if len(probe) != self.dim:
            raise RuntimeError(
                f"{model} produces {len(probe)}-dimensional vectors; the index expects {self.dim}."
            )

    @staticmethod
    def _load_tokenizer(model: str, cache_dir: str) -> Tokenizer:
        short = model.split("/")[-1]
        candidates = sorted(glob.glob(os.path.join(cache_dir, "**", "tokenizer.json"), recursive=True))
        preferred = [p for p in candidates if short.lower() in p.lower()] or candidates
        if not preferred:
            raise RuntimeError(f"tokenizer.json for {model} not found under {cache_dir}")
        tok = Tokenizer.from_file(preferred[0])
        tok.no_truncation()
        tok.no_padding()
        return tok

    def embed_documents(self, texts: list[str], batch_size: int = 8) -> list[list[float]]:
        # Batch 8: about the same throughput as 32 on CPU but a much lower memory peak in the API
        # process (measured in docs/embeddings.md).
        return [v.tolist() for v in self._model.embed(texts, batch_size=batch_size)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.embed([self._prefix + text]))).tolist()

    def count_tokens(self, text: str) -> int:
        return len(self._tokenizer.encode(text, add_special_tokens=False).ids)
