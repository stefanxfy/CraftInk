"""BgeReranker — production reranker for Phase B / Phase C (§5.2 of tech selection).

BAAI/bge-reranker-v2-m3 via FlagEmbedding's ``FlagReranker``. We compute
``compute_score([(query, passage)])`` for each (query, candidate) pair and
sort descending. This is the second-stage scorer after the dense + BM25
hybrid recall in C4 (HybridRetriever).

Why bge-reranker-v2-m3
----------------------
- Multilingual (matches bge-m3 retrieval)
- Designed to rerank bge-m3 candidates (cross-encoder trained on the
  same family of embeddings)
- MIT license, hosted on HuggingFace

Latency budget (per §5.2): ~100ms/pair on CPU, so we cap the rerank
candidate pool at Top-50 (50 pair ≈ 5s for the rerank step). Phase C4
must enforce this; the reranker itself is bounded by ``max_length``.
"""
from __future__ import annotations

import threading
from typing import Any, Optional, Protocol

_MODEL_NAME = "BAAI/bge-reranker-v2-m3"
_RERANKER_KEY = "bge-reranker-v2-m3"

# Process-wide default reranker. ``BgeReranker.default()`` returns this
# instance if set; otherwise constructs one on the fly (lazy load). The
# worker init (app/infrastructure/celery/app.py) eagerly sets a shared
# instance so the reranker is loaded once per worker process.
_default_reranker: Optional["BgeReranker"] = None


def set_default(reranker: "BgeReranker") -> None:
    """Install the process-wide default reranker.

    Mirrors ``EmbeddingService.set_default`` semantics — call this once
    at worker init so the reranker is loaded once per worker process.
    """
    global _default_reranker
    _default_reranker = reranker


class _FlagRerankerLike(Protocol):
    """Surface minimal we need from ``FlagReranker``.

    Defined here so tests can inject a fake without pulling FlagEmbedding
    into the test process.
    """

    def compute_score(
        self,
        sentence_pairs: Any,
        **kwargs: Any,
    ) -> Any: ...


class BgeReranker:
    """Cross-encoder reranker for bge-m3 retrieval candidates.

    A single instance is safe to share across the worker process for the
    same reasons as ``BgeM3Embedder`` — torch forward is pure-functional.

    Args:
        use_fp16: same memory-quality trade-off as ``BgeM3Embedder``.
        max_length: forward-pass sequence cap. 512 covers the
            (query=64, passage=448) cross-encoder budget we expect.
        model: optional injected model for tests.
    """

    model_name = _RERANKER_KEY

    def __init__(
        self,
        *,
        use_fp16: bool = True,
        max_length: int = 512,
        model: _FlagRerankerLike | None = None,
    ) -> None:
        self._use_fp16 = use_fp16
        self._max_length = max_length
        self._model: _FlagRerankerLike | None = model
        self._load_lock = threading.Lock()

    # -------------------------------------------------------------- public

    @property
    def full_model_name(self) -> str:
        return _MODEL_NAME

    def compute_scores(self, query: str, passages: list[str]) -> list[float]:
        """Score each (query, passage) pair. Returns one float per passage.

        Higher = more relevant. Empty ``passages`` returns ``[]`` (no
        model call). ``compute_score`` returns a list of floats in the
        same order as input; we forward that as-is.
        """
        if not passages:
            return []
        model = self._ensure_model()
        pairs = [(query, p) for p in passages]
        scores = model.compute_score(pairs, max_length=self._max_length)
        # FlagReranker returns numpy array in some configs; coerce to list
        # so callers (synchronous Pydantic serialization) don't see dtype
        # surprises.
        if hasattr(scores, "tolist"):
            scores = scores.tolist()
        return [float(s) for s in scores]

    def rerank(
        self,
        query: str,
        candidates: list[Any],
        *,
        text_attr: str = "content",
    ) -> list[tuple[Any, float]]:
        """Convenience: score ``candidates`` and return sorted
        ``(candidate, score)`` tuples, descending.

        ``text_attr`` selects the attribute on each candidate that holds
        the passage text (default ``"content"`` to match the chunk
        domain object). The caller picks the Top-K from the result.
        """
        if not candidates:
            return []
        texts = [getattr(c, text_attr) for c in candidates]
        scores = self.compute_scores(query, texts)
        ordered = sorted(zip(candidates, scores), key=lambda x: x[1], reverse=True)
        return ordered

    # -------------------------------------------------------------- helpers

    def _ensure_model(self) -> _FlagRerankerLike:
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is not None:
                return self._model
            from FlagEmbedding import FlagReranker  # local import

            self._model = FlagReranker(
                _MODEL_NAME,
                use_fp16=self._use_fp16,
                devices=None,
                max_length=self._max_length,
            )
            return self._model


def default_reranker() -> "BgeReranker":
    """Return the process-wide default reranker (lazy-constructed if none set).

    Mirrors ``EmbeddingService.default()`` — used by retrieval code paths
    that don't want to wire the reranker explicitly through DI.
    """
    if _default_reranker is None:
        set_default(BgeReranker())
    assert _default_reranker is not None  # for type checkers
    return _default_reranker


__all__ = ["BgeReranker", "set_default", "default_reranker"]
