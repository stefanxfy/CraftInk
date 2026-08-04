"""Embedding service for material chunks (T080 / US3 / FR-005).

The previous ``HashBasedEmbedder`` (256-dim trigram hash) has been removed
in Phase B: it never captured semantic meaning, was used only as a
search-pipeline placeholder, and the 256-dim column is replaced by
1024-dim bge-m3 vectors (see [docs/knowledge-base-rag-tech-selection.md §4](../docs/knowledge-base-rag-tech-selection.md) for the migration plan).

The current contract:
  - ``EmbeddingService`` accepts an ``Embedder`` (Protocol with
    ``model_name`` / ``dimension`` / ``embed(list[str])``).
  - The default embedder is **not** hard-coded. Production wires it up
    via ``EmbeddingService.set_default(BgeM3Embedder())`` at worker init
    (see ``infrastructure/celery/app.py``).
  - Tests either pass an embedder to the constructor or call
    ``set_default(...)`` inside a fixture with a ``finally`` reset.
  - Constructing ``EmbeddingService()`` with no embedder configured
    raises ``RuntimeError`` — silent fallback to a fake embedder would
    hide production wiring bugs.

All embeddings are L2-normalised so cosine similarity reduces to a dot
product (the pgvector operator we use).
"""
from __future__ import annotations

from typing import Protocol


class Embedder(Protocol):
    @property
    def model_name(self) -> str: ...
    @property
    def dimension(self) -> int: ...
    def embed(self, texts: list[str]) -> list[list[float]]: ...


def cosine_sim(a: list[float], b: list[float]) -> float:
    """Both vectors should be L2-normalised; range [-1, 1]."""
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


class EmbeddingService:
    """Thin facade — keeps call sites stable as the embedder swaps."""

    _default_embedder: Embedder | None = None

    def __init__(self, embedder: Embedder | None = None) -> None:
        if embedder is None:
            embedder = self._default_embedder
        if embedder is None:
            raise RuntimeError(
                "EmbeddingService has no embedder configured. "
                "Pass one explicitly or call EmbeddingService.set_default(...) "
                "once at process startup (worker_init / api startup)."
            )
        self._embedder: Embedder = embedder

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
        """Set the process-wide default embedder.

        Called once at worker init (see ``infrastructure/celery/app.py``).
        Tests use this in a ``try/finally`` to swap in a fake and reset.
        """
        cls._default_embedder = embedder

    @classmethod
    def default(cls) -> "EmbeddingService":
        emb = cls._default_embedder
        return cls(emb)


__all__ = ["EmbeddingService", "Embedder", "cosine_sim"]
