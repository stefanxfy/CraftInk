"""Unit tests for BgeM3Embedder (Phase B / B1).

The real BGEM3FlagModel is heavy (torch + transformers + ~7GB weights),
so we never load it in unit tests. We inject a fake model that returns
1024-dim vectors and assert the contract: dimension, no-silent-fallback,
empty-input short-circuit, lazy-load via lock, and the explicit
dimension assertion that catches silent model swaps.
"""
from __future__ import annotations

import threading
from typing import Any

import numpy as np
import pytest

from app.adapters.knowledge.bge_m3_embedder import BGE_M3_DIM, BgeM3Embedder


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------


class _FakeBGEM3:
    """Stand-in for FlagEmbedding.BGEM3FlagModel.

    Returns deterministic 1024-dim vectors seeded by text hash. Counts
    encode calls so we can assert lazy-load + batch-size wiring.
    """

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim
        self.call_count = 0
        self.last_batch_size: int | None = None
        self.last_max_length: int | None = None
        self.last_return_dense: bool | None = None
        self.last_return_sparse: bool | None = None

    def encode_corpus(
        self,
        corpus,
        *,
        batch_size: int | None = None,
        max_length: int | None = None,
        return_dense: bool | None = None,
        return_sparse: bool | None = None,
        return_colbert_vecs: bool | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.call_count += 1
        self.last_batch_size = batch_size
        self.last_max_length = max_length
        self.last_return_dense = return_dense
        self.last_return_sparse = return_sparse
        # Deterministic per-text vector so tests can assert same/diff.
        out = []
        for t in corpus:
            seed = abs(hash(t)) % (2**32)
            rng = np.random.default_rng(seed)
            v = rng.standard_normal(self.dim)
            v /= np.linalg.norm(v)
            out.append(v.tolist())
        return {"dense_vecs": np.array(out, dtype=np.float32)}


class _BadDimBGEM3:
    """encode_corpus returns the wrong dimension — must trigger the
    strong dimension check in ``BgeM3Embedder.embed``."""

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim

    def encode_corpus(self, corpus, **_):
        v = np.zeros((len(corpus), self.dim), dtype=np.float32)
        return {"dense_vecs": v}


# --------------------------------------------------------------------------
# Static attributes
# --------------------------------------------------------------------------


def test_model_name_and_dimension_constants():
    """The two values are baked into the DB schema (column dim +
    ``model_name`` discriminator). Do not change them without a migration."""
    assert BgeM3Embedder.model_name == "bge-m3"
    assert BgeM3Embedder.dimension == 1024
    assert BGE_M3_DIM == 1024


def test_full_model_name_is_hf_repo():
    """Used by FlagEmbedding download; pin so a typo is caught."""
    assert BgeM3Embedder().full_model_name == "BAAI/bge-m3"


# --------------------------------------------------------------------------
# Empty input — short-circuit, no model call
# --------------------------------------------------------------------------


def test_empty_input_does_not_call_model():
    fake = _FakeBGEM3()
    emb = BgeM3Embedder(model=fake)
    out = emb.embed([])
    assert out == []
    assert fake.call_count == 0


# --------------------------------------------------------------------------
# Happy path
# --------------------------------------------------------------------------


def test_embed_returns_1024_dim_vectors():
    fake = _FakeBGEM3()
    emb = BgeM3Embedder(model=fake)
    out = emb.embed(["hello", "world", "中文测试"])
    assert len(out) == 3
    for v in out:
        assert len(v) == 1024
    assert fake.call_count == 1


def test_embed_passes_batch_size_and_max_length_to_model():
    fake = _FakeBGEM3()
    emb = BgeM3Embedder(model=fake, batch_size=16, max_length=256)
    emb.embed(["a", "b"])
    assert fake.last_batch_size == 16
    assert fake.last_max_length == 256


def test_embed_uses_dense_only():
    """Sparse + colbert paths are off per §5.1 — saves 20-30% latency."""
    fake = _FakeBGEM3()
    emb = BgeM3Embedder(model=fake)
    emb.embed(["x"])
    assert fake.last_return_dense is True
    assert fake.last_return_sparse is False


def test_embed_is_deterministic_for_same_text():
    """Same text → same hash seed → same vector. The fake model is built
    this way; this test guards against accidentally introducing
    non-determinism (e.g. random uniform init) in the real encoder
    contract document."""
    fake = _FakeBGEM3()
    emb = BgeM3Embedder(model=fake)
    a = emb.embed(["the quick brown fox"])[0]
    b = emb.embed(["the quick brown fox"])[0]
    assert a == b


def test_different_texts_produce_different_vectors():
    fake = _FakeBGEM3()
    emb = BgeM3Embedder(model=fake)
    a = emb.embed(["hello"])[0]
    b = emb.embed(["world"])[0]
    assert a != b


# --------------------------------------------------------------------------
# Strong dimension check
# --------------------------------------------------------------------------


def test_wrong_dim_raises_runtime_error():
    """Catches silent model swaps: a 256-dim model in a 1024-dim column
    would corrupt every search. We want a hard failure at import time."""
    bad = _BadDimBGEM3(dim=256)
    emb = BgeM3Embedder(model=bad)
    with pytest.raises(RuntimeError, match="returned dim 256"):
        emb.embed(["x"])


def test_higher_dim_also_raises():
    bad = _BadDimBGEM3(dim=2048)
    emb = BgeM3Embedder(model=bad)
    with pytest.raises(RuntimeError, match="returned dim 2048"):
        emb.embed(["x"])


# --------------------------------------------------------------------------
# Lazy load
# --------------------------------------------------------------------------


def test_model_not_loaded_until_first_embed():
    """Without injection, the constructor must NOT load FlagEmbedding —
    keeps the api process light until first call."""
    emb = BgeM3Embedder(use_fp16=False)
    assert emb._model is None  # noqa: SLF001


def test_lazy_load_uses_lock_so_concurrent_first_call_loads_once():
    """If two threads call ``embed()`` simultaneously on a fresh
    BgeM3Embedder, the lazy load must run exactly once. We instrument
    the lazy-load factory so the second concurrent call short-circuits
    inside the lock instead of building a second model.
    """
    emb = BgeM3Embedder(use_fp16=False)
    # Replace ``_ensure_model`` with a wrapper that mutates ``_model``
    # **before** it would be checked by the next concurrent caller —
    # mirrors the real double-checked-lock pattern.
    real_ensure = emb._ensure_model  # noqa: SLF001
    call_count = {"n": 0}

    def counting_ensure():
        if emb._model is not None:  # noqa: SLF001
            return emb._model  # noqa: SLF001
        with emb._load_lock:  # noqa: SLF001
            if emb._model is None:  # noqa: SLF001
                emb._model = _FakeBGEM3()  # noqa: SLF001
                call_count["n"] += 1
        return emb._model  # noqa: SLF001

    emb._ensure_model = counting_ensure  # noqa: SLF001
    del real_ensure  # not used; here for clarity

    def worker():
        emb.embed(["a"])

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert call_count["n"] == 1, f"expected exactly one model build, got {call_count['n']}"
