"""Autouse fixtures scoped to unit tests only.

The prompt cache (``app.infrastructure.prompts.cache.cache``) is a
process-global module singleton. Integration tests under
``tests/integration/`` exercise the ``/v1/prompts`` write path, which
mutates that cache (write-through: PUT → ``cache.set_text``). Without
isolation, the cached rubric text a unit test sees depends on whether
an integration test ran first in the same session — e.g. an integration
PUT overwrites the rubric, and ``test_role_instruction`` then fails its
``"自评维度" in reflector_msg`` assertion.

This fixture resets the cache before AND after every unit test so they
run against the clean registry defaults, independent of execution order.

It also wires a deterministic 1024-dim ``_FakeBgeEmbedder`` into
``EmbeddingService.set_default`` so call sites that do
``EmbeddingService()`` (no explicit embedder) get a stub instead of
failing under the new "no silent fallback" contract. Tests that need a
custom embedder override by passing one explicitly to the constructor.

It lives here (not in ``tests/conftest.py``) on purpose: applying it to
integration tests would wipe the very write-through state those tests
assert against.
"""
from __future__ import annotations

import hashlib

import numpy as np
import pytest


class _FakeBgeEmbedder:
    """Deterministic 1024-dim embedder stand-in for BgeM3Embedder.

    Same shape as the one in ``test_embedding_service.py`` — kept here
    too so the conftest fixture doesn't need to import from a test file
    (importing test modules from conftest is a pytest footgun).
    """

    model_name = "bge-m3-fake"
    dimension = 1024

    def embed(self, texts):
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


@pytest.fixture(autouse=True)
def _isolate_prompt_cache():
    from app.infrastructure.prompts.cache import cache

    cache._entries.clear()
    cache._missed.clear()
    yield
    cache._entries.clear()
    cache._missed.clear()


@pytest.fixture(autouse=True)
def _default_embedder_for_unit_tests():
    """Install a deterministic fake embedder as the process default.

    Production code paths (``ImportMaterialHandler``, ``SearchMaterialQuery``)
    construct ``EmbeddingService()`` without an explicit embedder. With
    the Phase B contract, that would raise ``RuntimeError`` unless a
    default is set. This fixture wires the fake so the existing tests
    continue to work; production wiring is B5's ``worker_process_init``.
    """
    from app.adapters.knowledge.embedding_service import EmbeddingService

    EmbeddingService.set_default(_FakeBgeEmbedder())
    try:
        yield
    finally:
        EmbeddingService._default_embedder = None

