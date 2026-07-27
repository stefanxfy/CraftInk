"""Unit tests for EmbeddingService (T080 / US3).

Covers: deterministic output, dimension, L2 normalisation, cosine similarity
range, empty-string handling, and the EmbeddingService facade.
"""
from __future__ import annotations

import math

import pytest

from app.adapters.knowledge.embedding_service import (
    EmbeddingService,
    HashBasedEmbedder,
    cosine_sim,
)


def test_default_embedder_is_hash_based():
    svc = EmbeddingService()
    assert svc.model_name == "hash-trigram-v1"
    assert svc.dimension == 256


def test_embed_returns_vectors_of_correct_dimension():
    svc = EmbeddingService()
    vectors = svc.embed(["hello world", "another sentence", "短文本"])
    assert len(vectors) == 3
    for v in vectors:
        assert len(v) == 256


def test_embed_is_deterministic():
    svc = EmbeddingService()
    a = svc.embed_one("the quick brown fox")
    b = svc.embed_one("the quick brown fox")
    assert a == b


def test_different_inputs_produce_different_vectors():
    svc = EmbeddingService()
    a = svc.embed_one("hello")
    b = svc.embed_one("world")
    assert a != b


def test_vectors_are_l2_normalised():
    svc = EmbeddingService()
    for text in ("hello", "中文测试文本", "x" * 500, ""):
        v = svc.embed_one(text)
        norm = math.sqrt(sum(x * x for x in v))
        # Either the zero vector (empty input) or unit length.
        if norm > 0:
            assert abs(norm - 1.0) < 1e-6


def test_empty_string_embedding_is_zero_vector():
    svc = EmbeddingService()
    v = svc.embed_one("")
    assert all(x == 0.0 for x in v)


def test_cosine_sim_identical_is_one():
    svc = EmbeddingService()
    v = svc.embed_one("identical text")
    assert abs(svc.cosine_sim(v, v) - 1.0) < 1e-6


def test_cosine_sim_in_range():
    svc = EmbeddingService()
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


def test_embed_batch_returns_same_length_as_input():
    svc = EmbeddingService()
    texts = ["a", "bb", "ccc"] * 10
    vectors = svc.embed(texts)
    assert len(vectors) == len(texts)


def test_set_default_overrides_global_embedder():
    class _FakeEmbedder:
        model_name = "fake-v1"
        dimension = 4

        def embed(self, texts):
            return [[0.1, 0.2, 0.3, 0.4] for _ in texts]

    EmbeddingService.set_default(_FakeEmbedder())
    try:
        svc = EmbeddingService.default()
        assert svc.model_name == "fake-v1"
        assert svc.dimension == 4
        assert svc.embed_one("anything") == [0.1, 0.2, 0.3, 0.4]
    finally:
        # Reset to default for subsequent tests
        EmbeddingService.set_default(HashBasedEmbedder())


def test_hash_embedder_class_attributes():
    emb = HashBasedEmbedder()
    assert emb.model_name == "hash-trigram-v1"
    assert emb.dimension == 256