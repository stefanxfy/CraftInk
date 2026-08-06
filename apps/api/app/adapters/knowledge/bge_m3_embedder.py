"""BgeM3Embedder — production-grade dense embedder for Phase B (T080 / US3 / FR-005).

BAAI/bge-m3 (1024-dim) via FlagEmbedding's ``BGEM3FlagModel``. We only use
the **dense** output (``return_sparse=False``, ``return_colbert_vecs=False``)
per the selection in [docs/knowledge-base-rag-tech-selection.md §5.1](../docs/knowledge-base-rag-tech-selection.md):
the sparse head is unused (we get BM25 reverse-index from jieba instead),
and dropping it cuts inference latency ~20-30% per the FlagEmbedding README.

Lazy-loading matters here — importing FlagEmbedding pulls torch + transformers
(~hundreds of MB RSS). The api process must remain light until first
``embed()`` call (see [docs/agent-state-machine-and-chain-of-responsibility-design.md §5.5](../docs/agent-state-machine-and-chain-of-responsibility-design.md)):
"""
from __future__ import annotations

import threading
from typing import Any, Protocol

_DIM = 1024
_MODEL_NAME = "BAAI/bge-m3"
# Short identifier used in `material_embeddings.model_name` so we can
# distinguish "this row was embedded by bge-m3" from future embedders.
_EMBEDDER_KEY = "bge-m3"


class _BGEM3Like(Protocol):
    """Surface minimal we need from ``BGEM3FlagModel``.

    Defined here so tests can inject a fake without pulling FlagEmbedding
    (and its torch dependency chain) into the unit-test process.
    """

    def encode_corpus(
        self,
        corpus: Any,
        *,
        batch_size: int | None = ...,
        max_length: int | None = ...,
        return_dense: bool | None = ...,
        return_sparse: bool | None = ...,
        return_colbert_vecs: bool | None = ...,
        **kwargs: Any,
    ) -> dict[str, Any]: ...


class BgeM3Embedder:
    """1024-dim dense embedder backed by ``BAAI/bge-m3``.

    A single instance is thread-safe enough for the worker process: torch
    ops are serialized through the GIL on CPU, and bge-m3's forward is
    pure-functional (no hidden state). Concurrent ``embed()`` calls share
    the same model.

    Args:
        use_fp16: halve on-disk + RSS memory by using ``torch.float16`` for
            the forward pass. Quality loss is < 1% per the bge-m3 paper.
            Defaults to True on CPU (M1/x86_64 have FP16 fast paths in
            torch >= 2.1) — see B0 bench in ``var/bench/``.
        batch_size: chunked encode batch. 32 is the production default
            (matches the import pipeline's BATCH=32 chunk size).
        max_length: bge-m3 sequence cap. The selection doc marks 512 as
            the chunk target; 8192 is the model max but exceeds memory.
        model: optional injected model (for tests). When None, we lazy-load
            ``BGEM3FlagModel`` on first ``embed()``.
    """

    model_name = _EMBEDDER_KEY  # short identifier stored in DB
    dimension = _DIM

    def __init__(
        self,
        *,
        use_fp16: bool = True,
        batch_size: int = 32,
        max_length: int = 512,
        model: _BGEM3Like | None = None,
    ) -> None:
        self._use_fp16 = use_fp16
        self._batch_size = batch_size
        self._max_length = max_length
        self._model: _BGEM3Like | None = model
        # ``_load_lock`` serializes the lazy load so two concurrent first
        # callers don't both spin up FlagEmbedding (each ~7 GB).
        self._load_lock = threading.Lock()

    # -------------------------------------------------------------- public

    @property
    def full_model_name(self) -> str:
        """HuggingFace model id — used for download / cache lookup."""
        return _MODEL_NAME

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Encode ``texts`` into 1024-dim L2-normalised vectors.

        Returns Python ``list[list[float]]`` (not numpy) so it can flow
        through SQLAlchemy / JSON without np.float64 quirks. Empty input
        returns ``[]`` — no model call, no allocation.
        """
        if not texts:
            return []
        model = self._ensure_model()
        out = model.encode_corpus(
            texts,
            batch_size=self._batch_size,
            max_length=self._max_length,
            return_dense=True,
            return_sparse=False,
            return_colbert_vecs=False,
        )
        import numpy as np

        dense_vecs = out["dense_vecs"]
        # L1: explicit L2 normalisation so cosine similarity reduces to a
        # dot product (the pgvector operator ``search_chunks_by_vector``
        # uses). We do NOT rely on FlagEmbedding's ``normalize_embedding``
        # default — it has varied across versions, and the
        # ``EmbeddingService`` contract (embedding_service.py docstring)
        # promises unit-length vectors. Normalising here makes that
        # promise true regardless of the underlying library default.
        arr = np.asarray(dense_vecs, dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0  # guard zero vectors → stay zero
        arr = arr / norms
        # Materialise rows as plain Python floats so the dimension check
        # below sees a flat sequence (numpy scalars vary across versions)
        # and the values flow through SQLAlchemy/JSON without np.float64.
        rows = [list(map(float, row)) for row in arr]
        # Strong dimension check — catches silent model swaps (e.g. someone
        # rewiring ``_MODEL_NAME`` to a different BAAI model) before the
        # 256-dim / 1024-dim mismatch corrupts every search.
        for idx, row in enumerate(rows):
            if len(row) != _DIM:
                raise RuntimeError(
                    f"bge-m3 returned dim {len(row)} at index {idx}, expected {_DIM}; "
                    f"check model_name or FlagEmbedding return_dense"
                )
        return rows

    # -------------------------------------------------------------- helpers

    def _ensure_model(self) -> _BGEM3Like:
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is not None:  # double-check after acquiring lock
                return self._model
            from FlagEmbedding import BGEM3FlagModel  # local import: keeps module import light

            self._model = BGEM3FlagModel(
                _MODEL_NAME,
                use_fp16=self._use_fp16,
                use_bf16=False,
                devices=None,  # auto: cuda if available, else cpu
                return_dense=True,
                return_sparse=False,
                return_colbert_vecs=False,
            )
            return self._model


__all__ = ["BgeM3Embedder", "BGE_M3_DIM"]
BGE_M3_DIM = _DIM  # re-export for downstream (model column dim, search checks)
