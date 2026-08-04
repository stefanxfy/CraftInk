"""Unit tests for EmbeddingService (T080 / US3) — Phase B update.

Phase B removed ``HashBasedEmbedder``. The EmbeddingService now requires
an embedder (either passed in or installed via ``set_default``). These
tests use a deterministic ``_FakeBgeEmbedder`` stand-in (1024-dim, seeded
by text hash, L2-normalised) so they stay fast and offline. The Phase B
plan keeps the contract identical: model_name / dimension / embed / set_default.
"""
from __future__ import annotations

import hashlib
import math

import numpy as np
import pytest

from app.adapters.knowledge.embedding_service import (
    Embedder,
    EmbeddingService,
    cosine_sim,
)


# --------------------------------------------------------------------------
# Stub: deterministic 1024-dim embedder
# --------------------------------------------------------------------------


class _FakeBgeEmbedder:
    """Deterministic 1024-dim embedder stand-in for BgeM3Embedder.

    Seeds ``numpy.random.default_rng`` from a blake2b hash of the text, then
    draws a 1024-dim vector and L2-normalises it. Properties required by
    the Embedder contract:

    - deterministic: same text → same vector
    - same length as input
    - unit length for non-empty input; zero vector for empty input
    - different inputs → different vectors (with overwhelming probability)
    """

    model_name = "bge-m3-fake"
    dimension = 1024

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            if not t:
                out.append([0.0] * self.dimension)
                continue
            seed = int.from_bytes(
                hashlib.blake2b(t.encode("utf-8"), digest_size=8).digest(),
                "big",
            )
            rng = np.random.default_rng(seed)
            v = rng.standard_normal(self.dimension)
            v /= np.linalg.norm(v)
            out.append(v.tolist())
        return out


@pytest.fixture
def svc() -> EmbeddingService:
    return EmbeddingService(embedder=_FakeBgeEmbedder())


# --------------------------------------------------------------------------
# Default behaviour
# --------------------------------------------------------------------------


def test_default_embedder_must_be_configured():
    """Constructing with nothing configured must raise — the previous
    ``HashBasedEmbedder`` fallback is gone, and a silent fallback would
    hide wiring bugs in production."""
    EmbeddingService._default_embedder = None
    with pytest.raises(RuntimeError, match="no embedder configured"):
        EmbeddingService()


def test_set_default_overrides_global_embedder():
    EmbeddingService.set_default(_FakeBgeEmbedder())
    try:
        svc = EmbeddingService.default()
        assert svc.model_name == "bge-m3-fake"
        assert svc.dimension == 1024
        # Smoke: a real embed call goes through the global embedder.
        v = svc.embed_one("anything")
        assert len(v) == 1024
    finally:
        EmbeddingService._default_embedder = None


def test_constructor_takes_explicit_embedder():
    """An explicit embedder is used regardless of the global default."""
    svc = EmbeddingService(embedder=_FakeBgeEmbedder())
    assert svc.model_name == "bge-m3-fake"
    assert svc.dimension == 1024


# --------------------------------------------------------------------------
# Embedding semantics (unchanged from Phase A)
# --------------------------------------------------------------------------


def test_embed_returns_vectors_of_correct_dimension(svc):
    vectors = svc.embed(["hello world", "another sentence", "短文本"])
    assert len(vectors) == 3
    for v in vectors:
        assert len(v) == 1024


def test_embed_is_deterministic(svc):
    a = svc.embed_one("the quick brown fox")
    b = svc.embed_one("the quick brown fox")
    assert a == b


def test_different_inputs_produce_different_vectors(svc):
    a = svc.embed_one("hello")
    b = svc.embed_one("world")
    assert a != b


def test_vectors_are_l2_normalised(svc):
    for text in ("hello", "中文测试文本", "x" * 500, ""):
        v = svc.embed_one(text)
        norm = math.sqrt(sum(x * x for x in v))
        if norm > 0:
            assert abs(norm - 1.0) < 1e-6


def test_empty_string_embedding_is_zero_vector(svc):
    v = svc.embed_one("")
    assert all(x == 0.0 for x in v)


def test_cosine_sim_identical_is_one(svc):
    v = svc.embed_one("identical text")
    assert abs(svc.cosine_sim(v, v) - 1.0) < 1e-6


def test_cosine_sim_in_range(svc):
    pairs = [
        ("the cat sat on the mat", "a feline on a rug"),
        ("python is a snake", "python is a programming language"),
        ("hello world", "completely unrelated content here"),
    ]
    for a, b in pairs:
        sim = svc.cosine_sim(svc.embed_one(a), svc.embed_one(b))
        assert -1.0 <= sim <= 1.0


def test_cosine_sim_handles_empty_input():
    assert cosine_sim([], []) == 0.0
    assert cosine_sim([1.0], []) == 0.0
    assert cosine_sim([1.0, 2.0], [1.0]) == 0.0


def test_embed_batch_returns_same_length_as_input(svc):
    texts = ["a", "bb", "ccc"] * 10
    vectors = svc.embed(texts)
    assert len(vectors) == len(texts)


# --------------------------------------------------------------------------
# Embedder Protocol — explicit structural check
# --------------------------------------------------------------------------


def test_fake_bge_embedder_satisfies_protocol():
    """The stub really matches the runtime-checkable portion of the
    Protocol — guards against accidental signature drift."""
    emb: Embedder = _FakeBgeEmbedder()
    assert emb.model_name == "bge-m3-fake"
    assert emb.dimension == 1024
    assert emb.embed(["x"])  # truthy
