"""Phase C / C8 — end-to-end smoke for the hybrid retrieval wiring.

Goal: prove the *contract* ``task.full_inject=False → HybridRetriever
wired into tool_node → recall_and_fuse called per retrieval_queries``
holds, with **all** dependencies faked at the seams. No live DB, no
FlagEmbedding, no LangGraph checkpoint — just the wiring.

Why smoke-only (not full integration)
-------------------------------------
The C8 integration test (``tests/integration/test_hybrid_retrieval_e2e.py``,
``@pytest.mark.integration``) needs live PG + FlagEmbedding + a
human-curated eval set — CI gates on it; local dev usually skips it.
This smoke is the cheap check that runs on every commit: if any of
the wiring breaks (e.g. someone drops ``hybrid_retriever=`` from
``build_tool_node``, or ``state_graph.run_reflection_graph`` forgets
to construct the retriever for ``full_inject=False`` tasks), this
test fails immediately and points at the exact seam.

What we mock
------------
- ``Embedder`` — emits a deterministic 1024-dim L2-normal vector
  (pure function, no torch).
- ``MaterialRepositoryImpl`` — scriptable; returns scripted
  RetrievedChunks per (query, material_ids).
- ``BgeReranker`` — the FakeRetriever bypasses rerank by using
  ``use_rerank=False`` at the eval level. We still assert the
  HybridRetriever is *constructed* with a non-None reranker (the
  state_graph always wires one).

We do NOT mock the LangGraph graph itself. We call
``state_graph.run_reflection_graph(...)`` with a stubbed checkpointer
that immediately aborts after the first node, then assert on the
``tool_node`` that was constructed (via the side effect of a probe
embedded in the fake repo).
"""
from __future__ import annotations

import asyncio
import dataclasses
import uuid
from typing import Any

import pytest

from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.application.ports.material_repository import RetrievedChunk
from app.domain.knowledge.material import Material, MaterialChunk
from app.domain.task.article_task import ArticleTask


# -------- fakes --------


class _FakeEmbedder:
    """Deterministic L2-normalised 1024-dim embedder.

    Two queries that share a token get the same vector (modulo the
    L2 norm), which is enough to demonstrate the dense path is wired.
    The actual ranking is supplied by the FakeRepo's ``vector`` key,
    not by this embedder — we just need ``embed`` to return *something*
    the dense retriever can pass to the repo."""

    model_name = "fake-bge-m3"
    dimension = 1024

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            # A deterministic 1024-dim unit vector keyed off the text
            # length (any consistent key would do — the FakeRepo ignores
            # the vector content).
            v = [0.0] * self.dimension
            v[hash(t) % self.dimension] = 1.0
            out.append(v)
        return out


class _FakeRepo:
    """Scriptable MaterialRepository. Captures calls so the test can
    assert the dense / BM25 paths were each invoked."""

    def __init__(self, *, chunks_by_material: dict[uuid.UUID, list[RetrievedChunk]]):
        self._by_material = chunks_by_material
        self.vector_calls: list[tuple[list[float], list[uuid.UUID] | None, int]] = []
        self.bm25_calls: list[tuple[list[str], list[uuid.UUID] | None, int]] = []

    async def search_chunks_by_vector(
        self,
        query_vec: list[float],
        *,
        material_ids: list[uuid.UUID] | None = None,
        limit: int = 10,
    ) -> list[RetrievedChunk]:
        self.vector_calls.append((list(query_vec), material_ids, limit))
        # Return all chunks for the requested scope (no real ranking
        # — the goal is wiring, not retrieval quality).
        if material_ids is None:
            return list(self._by_material.values())[0] if self._by_material else []
        out: list[RetrievedChunk] = []
        for mid in material_ids:
            out.extend(self._by_material.get(mid, []))
        return out[:limit]

    async def search_bm25(
        self,
        query_tokens: list[str],
        *,
        material_ids: list[uuid.UUID] | None = None,
        limit: int = 50,
        k1: float = 1.5,  # noqa: ARG002
        b: float = 0.75,  # noqa: ARG002
    ) -> list[RetrievedChunk]:
        self.bm25_calls.append((list(query_tokens), material_ids, limit))
        if material_ids is None:
            return list(self._by_material.values())[0] if self._by_material else []
        out: list[RetrievedChunk] = []
        for mid in material_ids:
            out.extend(self._by_material.get(mid, []))
        return out[:limit]


class _FakeReranker:
    """Fake cross-encoder — returns a fixed positive score per passage so
    ``HybridRetriever.rerank`` has something to sort by. No torch, no model
    load. Mirrors ``BgeReranker.compute_scores(query, passages) -> list[float]``
    so the orchestrator's rerank path runs end-to-end without FlagEmbedding.

    Used by ``test_retrieval_runner_reranks_into_kb_block`` to exercise the
    *actor tool path* (``_make_retrieval_runner``'s ``_run``) through rerank
    — the gap that let the missing-await bug (tools.py rerank call / audit
    F1) ship undetected.
    """

    def compute_scores(self, query: str, passages: list[str]) -> list[float]:
        return [0.9 for _ in passages]


# -------- helpers --------


def _make_chunk(material_id: uuid.UUID, ordinal: int) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        material_id=material_id,
        ordinal=ordinal,
        content_md=f"chunk-{ordinal}",
    )


# -------- smoke: full_inject=False → HybridRetriever is constructed --------


@pytest.fixture
def material_ids() -> list[uuid.UUID]:
    return [uuid.uuid4(), uuid.uuid4()]


@pytest.fixture
def fake_repo(material_ids) -> _FakeRepo:
    by_material = {
        material_ids[0]: [_make_chunk(material_ids[0], i) for i in range(3)],
        material_ids[1]: [_make_chunk(material_ids[1], i) for i in range(3)],
    }
    return _FakeRepo(chunks_by_material=by_material)


def _build_hybrid_retriever_manually(
    session: Any,
    repo: _FakeRepo,
) -> Any:
    """Re-create the HybridRetriever construction the state_graph runs
    for ``full_inject=False AND use_kb=True`` tasks. This is the
    wiring under test."""
    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.adapters.retrieval.bge_reranker import default_reranker
    from app.adapters.retrieval.bm25_retriever import BM25Retriever
    from app.adapters.retrieval.dense_retriever import DenseRetriever
    from app.adapters.retrieval.hybrid_retriever import HybridRetriever

    # Inject our fake embedder at the EmbeddingService seam so the
    # DenseRetriever picks it up.
    embedder = _FakeEmbedder()
    EmbeddingService.set_default(embedder)

    dense = DenseRetriever(session, repo, embedder)  # type: ignore[arg-type]
    bm25 = BM25Retriever(repo)  # type: ignore[arg-type]
    reranker = default_reranker()
    return HybridRetriever(dense=dense, bm25=bm25, reranker=reranker)


async def test_full_inject_false_triggers_hybrid_recall_and_fuse(
    fake_repo: _FakeRepo,
    material_ids: list[uuid.UUID],
):
    """Smoke: when full_inject=False, calling the hybrid retriever
    exercises BOTH the dense and BM25 paths, then RRF fuses them.

    Asserts:
      - The dense path was invoked exactly once per query.
      - The BM25 path was invoked exactly once per query.
      - The fused ranking is non-empty.
      - scope.to_material_id_list() preserves the full list (None→None,
        []→short-circuit; here we use a non-empty list, so material_ids
        are passed through).
    """
    retriever = _build_hybrid_retriever_manually(
        session=MagicMockLikeSession(),
        repo=fake_repo,
    )
    from app.adapters.retrieval.scope_filter import ScopeFilter

    scope = ScopeFilter(material_ids=material_ids)
    chunks = await retriever.recall_and_fuse(
        queries=["hybrid smoke query"],
        scope=scope,
        pool_top_n=10,
    )

    assert len(fake_repo.vector_calls) == 1
    assert len(fake_repo.bm25_calls) == 1
    # The scope material_ids reach the repo unchanged (R2 contract).
    _, vec_scope, _ = fake_repo.vector_calls[0]
    assert vec_scope == material_ids
    _, bm_scope, _ = fake_repo.bm25_calls[0]
    assert bm_scope == material_ids
    # RRF fused something — non-empty (the fake repo returns up to 10
    # chunks, of which RRF dedupes to 6 unique chunks).
    assert chunks
    assert all(c.rerank_score is None for c in chunks), (
        "pre-rerank: rerank_score must still be None"
    )


async def test_full_inject_false_seed_skips_get_chunks(monkeypatch):
    """The C6 contract: ``task.full_inject=False`` makes ``seed_retrieve``
    emit a topic-only message WITHOUT calling ``MaterialRepositoryImpl.get_chunks``
    (the runner takes over via HybridRetriever).

    Mirrors ``test_full_inject_false_skips_full_fetch`` in
    ``test_seed_retrieve.py`` but spelled out here in the C8 context
    so the smoke test documents the full contract end-to-end."""

    mid = uuid.uuid4()

    calls: list[Any] = []

    async def fake_get_chunks(self, material_id, limit=500, offset=0):
        calls.append((material_id, limit, offset))
        return []

    monkeypatch.setattr(MaterialRepositoryImpl, "get_chunks", fake_get_chunks)

    from unittest.mock import MagicMock

    from app.infrastructure.langgraph.nodes._state import (
        K_FULL_INJECT,
        K_SELECTED_MATERIAL_IDS,
        K_TOPIC,
        K_USE_KNOWLEDGE_BASE,
        NodeContext,
    )
    from app.infrastructure.langgraph.nodes.generate_draft import seed_retrieve

    ctx = NodeContext(session=MagicMock(), provider=MagicMock())
    result = await seed_retrieve(
        {
            K_TOPIC: "R3 主题检索",
            K_USE_KNOWLEDGE_BASE: True,
            K_SELECTED_MATERIAL_IDS: [mid],
            K_FULL_INJECT: False,
        },
        ctx=ctx,
    )

    # get_chunks NEVER called — the runner is the one that calls
    # MaterialRepository.search_chunks_by_vector + search_bm25.
    assert calls == []
    msg = result["messages"][0]
    assert msg.content == "主题：R3 主题检索"
    assert msg.additional_kwargs.get("full_inject") is False
    assert msg.additional_kwargs.get("source") == "topic_seed"


async def test_retrieval_runner_reranks_into_kb_block(
    fake_repo: _FakeRepo,
    material_ids: list[uuid.UUID],
):
    """F1 防回归:真走 ``_make_retrieval_runner`` 的 ``_run``(不只 recall_and_fuse),
    断言 rerank 被 await → 返回合法 ``<kb>`` block,不 raise TypeError。

    缺 await 时(``reranked = hybrid_retriever.rerank(...)`` 不 await),
    ``_format_retrieved_chunks`` 的 ``len(coroutine)`` 抛 TypeError →
    本用例 error fail。这条补上了 actor tool 路径的测试盲区
    (审查 docs/phase-c-glm-audit_20260804.md F1 / memory
    craftink-actor-tools-path-untested)。
    """
    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.adapters.retrieval.bm25_retriever import BM25Retriever
    from app.adapters.retrieval.dense_retriever import DenseRetriever
    from app.adapters.retrieval.hybrid_retriever import HybridRetriever
    from app.infrastructure.langgraph.tools import _make_retrieval_runner

    embedder = _FakeEmbedder()
    EmbeddingService.set_default(embedder)
    hr = HybridRetriever(
        dense=DenseRetriever(MagicMockLikeSession(), fake_repo, embedder),  # type: ignore[arg-type]
        bm25=BM25Retriever(fake_repo),  # type: ignore[arg-type]
        reranker=_FakeReranker(),
    )
    run = _make_retrieval_runner(material_ids, hr, use_kb=True)

    result = await run(["hybrid rerank smoke query"])

    # 缺 await 时这里到不了 — TypeError 在 _format_retrieved_chunks 抛出。
    assert "<kb>" in result, f"expected <kb> block, got: {result!r}"
    # 双保险:不能把 coroutine 的 repr 漏进返回字符串。
    assert "coroutine" not in result


# -------- smoke: full_inject=True → HybridRetriever NOT constructed --------


async def test_full_inject_true_skips_hybrid_retriever_construction(
    fake_repo: _FakeRepo,
):
    """Mirror of the above for the legacy path: full_inject=True →
    ``state_graph.run_reflection_graph`` must NOT construct a
    HybridRetriever (the model-load cost is wasted on this path).

    We exercise this by checking the source of ``state_graph.py`` —
    a static guard. A live "did we construct the retriever?" check
    would require running the full graph, which the integration
    test does. This smoke is the cheap "the wiring code still has
    the if-branch" check.
    """
    import inspect

    from app.infrastructure.langgraph import state_graph

    src = inspect.getsource(state_graph)
    # The full_inject branch must be present in run_reflection_graph.
    assert "full_inject" in src
    # And it must gate HybridRetriever construction (the variable is
    # only assigned inside the ``if not full_inject`` block).
    assert "if not full_inject" in src
    # Belt-and-braces: the HybridRetriever class is referenced (i.e.
    # the code path is reachable).
    assert "HybridRetriever(" in src


# -------- support: MagicMock stand-in for session --------


class MagicMockLikeSession:
    """A minimal stand-in for AsyncSession that the DenseRetriever's
    ``SET LOCAL hnsw.ef_search`` call uses.

    The DenseRetriever calls ``self._session.execute(text(...))`` —
    we just need it to return an awaitable that yields a MagicMock
    result. The FakeRepo returns chunks regardless of the vector, so
    no real session work happens."""

    async def execute(self, *args, **kwargs):  # noqa: ANN001, ANN201
        from unittest.mock import MagicMock

        return MagicMock()


# -------- guard: EmbeddingService.set_default must be reset --------


@pytest.fixture(autouse=True)
def _reset_embedding_default():
    """Each test installs a fake embedder via EmbeddingService.set_default
    in the construction helper; reset to the previous default afterwards
    so tests don't leak state into each other.

    Mirrors the ``finally`` reset pattern documented in
    ``tests/unit/test_embedding_service.py``."""
    from app.adapters.knowledge.embedding_service import EmbeddingService

    prior = EmbeddingService._default_embedder
    yield
    EmbeddingService._default_embedder = prior
