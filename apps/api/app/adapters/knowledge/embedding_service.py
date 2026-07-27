"""Embedding service for material chunks (T080 / US3 / FR-005).

Strategy:
  - Default: deterministic hash-based 256-dim vectors. This keeps tests fast
    and lets `SearchMaterialQuery` work without an external LLM dependency.
  - Pluggable: a future real embedder can swap in via the `set_default()`
    class method without changing call sites.
  - L2-normalised so cosine similarity reduces to dot product.

The hash-based embedder is *not* a real language model — it does not capture
semantic meaning beyond bag-of-trigrams. It exists so:
  1. Tests are reproducible.
  2. The pgvector pipeline is wired end-to-end without paying LLM costs.
  3. Real embeddings can drop in later (US7 polish).
"""
from __future__ import annotations

import hashlib
import math
from typing import Iterable, Protocol


_DIM = 256


def _tokenise(text: str) -> Iterable[str]:
    """Character-trigram bag — language-agnostic, deterministic."""
    text = text.lower().strip()
    if not text:
        return []
    if len(text) < 3:
        return [text]
    return (text[i : i + 3] for i in range(len(text) - 2))


class Embedder(Protocol):
    @property
    def model_name(self) -> str: ...
    @property
    def dimension(self) -> int: ...
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashBasedEmbedder:
    """Deterministic trigram-hash embedder; L2-normalised output."""

    model_name = "hash-trigram-v1"
    dimension = _DIM

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [_embed_one(t) for t in texts]


def _embed_one(text: str) -> list[float]:
    vec = [0.0] * _DIM
    for token in _tokenise(text):
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % _DIM
        sign = 1.0 if (digest[4] & 1) else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0:
        return vec
    return [x / norm for x in vec]


def cosine_sim(a: list[float], b: list[float]) -> float:
    """Both vectors should be L2-normalised; range [-1, 1]."""
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


class EmbeddingService:
    """Thin facade — keeps call sites stable as the embedder swaps."""

    def __init__(self, embedder: Embedder | None = None) -> None:
        self._embedder: Embedder = embedder or HashBasedEmbedder()

    @property
    def model_name(self) -> str:
        return self._embedder.model_name

    @property
    def dimension(self) -> int:
        return self._embedder.dimension

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._embedder.embed(texts)

    def embed_one(self, text: str) -> list[float]:
        return self._embedder.embed([text])[0]

    def cosine_sim(self, a: list[float], b: list[float]) -> float:
        return cosine_sim(a, b)

    @classmethod
    def set_default(cls, embedder: Embedder) -> None:
        """Test seam — replace the global embedder (single instance per process)."""
        cls._default_embedder = embedder  # type: ignore[attr-defined]

    @classmethod
    def default(cls) -> "EmbeddingService":
        emb = getattr(cls, "_default_embedder", None)
        return cls(emb)