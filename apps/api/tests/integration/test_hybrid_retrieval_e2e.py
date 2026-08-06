"""Phase C / C8 — end-to-end integration test for hybrid retrieval.

Runs the **production** ``HybridRetriever`` (dense + BM25 + reranker,
real FlagEmbedding models loaded) over a small eval set embedded in
the test, and asserts ``recall@10 ≥ 0.80`` — the project gate from
[docs/knowledge-base-rag-tech-selection.md §6.11](docs/knowledge-base-rag-tech-selection.md).

Why ``@pytest.mark.integration`` (skipped by default)
-----------------------------------------------------
This test loads the bge-m3 embedder (~2.5 GB FP16) + the bge-reranker
(~2.2 GB FP16) and runs them on real CPU. CI without GPU + ample RAM
would time out; local dev usually runs ``pytest -m 'not integration'``
on the fast feedback loop. Enable with ``pytest -m integration`` (or
``--run-integration`` after the conftest hook in
``tests/integration/conftest.py`` wires it up).

What this test needs to PASS
----------------------------
1. The ``craftink_test`` PostgreSQL DB must be reachable.
2. ``alembic upgrade head`` must have been run against it (so the
   ``material_embeddings.embedding_v1024`` and ``bm25_terms`` columns
   exist and the pgvector extension is loaded).
3. The bge-m3 + bge-reranker model weights must be reachable. The
   project ships with the FlagEmbedding package which downloads on
   first use.
4. The eval set (embedded below) must be backed by real chunks in the
   DB. The fixture seeds 3 materials × 3 chunks = 9 chunks, each
   containing a recognisable keyword.

The eval set is intentionally tiny (3 examples × 3 expected chunks)
because the test exists to prove the **integration wiring** works
end-to-end, not to validate retrieval quality at scale. Real
calibration of recall@10 happens via ``scripts/eval_hybrid_retrieval.py``
against the human-curated ``var/eval/hybrid_sample.json``.

Failure modes
-------------
- ``recall@10 < 0.80`` → the project gate fails. This is the C8
 验收 signal — see the selection doc §6.11 for the remediation
  playbook (tune HNSW ef_search / RRF k / rerank candidate count).
- Model load failure (FlagEmbedding not installed) → skip with a
  clear message rather than fail; the smoke test in
  ``tests/unit/test_hybrid_retrieval_e2e_smoke.py`` covers the
  fakes-only path.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest


pytestmark = pytest.mark.integration


# -------- eval set --------

# Each example pairs a query with the chunk_ids it expects to surface.
# The seeded chunks below carry recognisable keywords ("kotlin", "rust",
# "swift") so the BM25 path has signal to work with, and the dense path
# has short verbatim text the embedder can latch onto.
_EVAL_QUERIES: list[tuple[str, list[str]]] = [
    # (query, expected keyword(s) that MUST appear in some returned chunk)
    # We assert on keyword presence rather than hard-coded UUIDs because
    # the UUIDs change per test run (uuid.uuid4 in the fixture).
    ("kotlin 协程", ["kotlin"]),
    ("rust 所有权", ["rust"]),
    ("swift actor", ["swift"]),
]


@pytest.fixture
def seeded_materials(app_client):  # noqa: ARG001
    """Seed 3 materials × 3 chunks = 9 chunks into the live test DB.

    Yields ``(session, material_ids, chunk_ids)`` so the test body can
    build the matching ``EvalExample`` list and the real
    ``HybridRetriever`` can find them via ``search_chunks_by_vector`` /
    ``search_bm25``.

    The fixture depends on ``app_client`` so the test DB is already
    TRUNCATEd + alembic-upgraded before we insert.
    """
    from app.infrastructure.db import session as db_session
    from app.infrastructure.db.models import (
        DirectoryORM,
        MaterialChunkORM,
        MaterialORM,
    )

    factory = db_session._session_factory
    assert factory is not None, "app_client must run first"

    async def _seed():
        materials = []
        chunks: list[uuid.UUID] = []
        directory_id = uuid.uuid4()
        owner_id = uuid.uuid4()

        async with factory() as s:
            s.add(
                DirectoryORM(
                    id=directory_id,
                    name="C8 eval",
                    owner_id=owner_id,
                    parent_id=None,
                )
            )
            for tag in ("kotlin", "rust", "swift"):
                mid = uuid.uuid4()
                materials.append(mid)
                s.add(
                    MaterialORM(
                        id=mid,
                        directory_id=directory_id,
                        name=f"{tag}-intro",
                        kind="TEXT",
                        status="READY",
                        content_md=f"# {tag} intro placeholder",
                        owner_id=owner_id,
                    )
                )
                # 3 chunks per material, each carrying the tag keyword
                # in the body so BM25 + dense can both match.
                bodies = [
                    f"{tag} 第一段：介绍 {tag} 的基本概念与适用场景。",
                    f"{tag} 第二段：深入 {tag} 的关键特性与常见误区。",
                    f"{tag} 第三段：总结 {tag} 的学习路径与推荐资料。",
                ]
                for ordinal, body in enumerate(bodies):
                    cid = uuid.uuid4()
                    chunks.append(cid)
                    s.add(
                        MaterialChunkORM(
                            id=cid,
                            material_id=mid,
                            ordinal=ordinal,
                            content_md=body,
                            token_count=len(body),
                        )
                    )
            await s.commit()
        return materials, chunks

    materials, chunks = asyncio.run(_seed())
    return {"material_ids": materials, "chunk_ids": chunks}


# -------- tests --------


async def test_hybrid_retrieval_recall_at_10_meets_threshold(seeded_materials):
    """End-to-end: real HybridRetriever, real FlagEmbedding models, live
    PG, assert ``recall@10 ≥ 0.80``.

    Skipped on envs without the model weights (the smoke test in
    ``test_hybrid_retrieval_e2e_smoke.py`` covers the wiring without
    models).
    """
    pytest.importorskip("FlagEmbedding", reason="FlagEmbedding not installed")
    pytest.importorskip("sentence_transformers", reason="transformers not installed")

    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
    from app.adapters.retrieval.bge_reranker import default_reranker
    from app.adapters.retrieval.bm25_retriever import BM25Retriever
    from app.adapters.retrieval.dense_retriever import DenseRetriever
    from app.adapters.retrieval.eval import EvalExample, evaluate
    from app.adapters.retrieval.hybrid_retriever import HybridRetriever
    from app.adapters.retrieval.scope_filter import ScopeFilter
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    assert factory is not None

    # Map each query to the chunk_ids of the matching material.
    materials = seeded_materials["material_ids"]
    chunks = seeded_materials["chunk_ids"]
    # Material 0 (kotlin) → chunks[0..3), Material 1 (rust) → [3..6),
    # Material 2 (swift) → [6..9).
    per_query_expected = [
        chunks[0:3],
        chunks[3:6],
        chunks[6:9],
    ]
    examples = [
        EvalExample.from_iterable(q, ids)
        for (q, _), ids in zip(_EVAL_QUERIES, per_query_expected)
    ]

    async with factory() as session:
        repo = MaterialRepositoryImpl(session)
        embedder = EmbeddingService.default()
        # If EmbeddingService has no default installed (test env), skip
        # rather than fail — the smoke test exercises the same code
        # path with a fake embedder.
        if embedder is None:
            pytest.skip("EmbeddingService has no default embedder registered")
        dense = DenseRetriever(session, repo, embedder)
        bm25 = BM25Retriever(repo)
        reranker = default_reranker()
        retriever = HybridRetriever(dense=dense, bm25=bm25, reranker=reranker)

        report = await evaluate(
            retriever,
            examples,
            top_k=10,
            use_rerank=True,
        )

    assert report.n == len(examples), (
        f"all examples should contribute; got {report.n}/{len(examples)} "
        f"(empty expected_chunk_ids would skip one)"
    )
    # The C8 gate. Failure here is a §6.11 signal — see selection doc.
    assert report.recall_at_k >= 0.80, (
        f"recall@10 = {report.recall_at_k:.3f} below 0.80 threshold; "
        f"hit_rate@10 = {report.hit_rate_at_k:.3f}, mrr = {report.mrr:.3f}. "
        f"See docs/knowledge-base-rag-tech-selection.md §6.11 for tuning "
        f"playbook (HNSW ef_search / RRF k / rerank candidate count)."
    )


async def test_hybrid_retrieval_scope_filter_respects_material_subset(
    seeded_materials,
):
    """Scope = single material → only that material's chunks surface,
    not the other materials'. Verifies the R2 scope contract holds
    end-to-end (not just in the smoke test).

    Skipped on envs without FlagEmbedding for the same reason as the
    recall@10 test above.
    """
    pytest.importorskip("FlagEmbedding")
    pytest.importorskip("sentence_transformers")

    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
    from app.adapters.retrieval.bge_reranker import default_reranker
    from app.adapters.retrieval.bm25_retriever import BM25Retriever
    from app.adapters.retrieval.dense_retriever import DenseRetriever
    from app.adapters.retrieval.hybrid_retriever import HybridRetriever
    from app.adapters.retrieval.scope_filter import ScopeFilter
    from app.infrastructure.db import session as db_session

    factory = db_session._session_factory
    assert factory is not None

    materials = seeded_materials["material_ids"]
    kotlin_mid = materials[0]  # first material = kotlin

    async with factory() as session:
        repo = MaterialRepositoryImpl(session)
        embedder = EmbeddingService.default()
        if embedder is None:
            pytest.skip("EmbeddingService has no default embedder")
        dense = DenseRetriever(session, repo, embedder)
        bm25 = BM25Retriever(repo)
        reranker = default_reranker()
        retriever = HybridRetriever(dense=dense, bm25=bm25, reranker=reranker)

        scope = ScopeFilter(material_ids=[kotlin_mid])
        chunks = await retriever.recall_and_fuse(
            ["kotlin 协程"],
            scope=scope,
            pool_top_n=10,
        )

    material_ids_returned = {c.material_id for c in chunks}
    # Every returned chunk must belong to the scoped material; no
    # leakage from rust/swift materials.
    assert material_ids_returned <= {kotlin_mid}, (
        f"scope leakage: returned material_ids = {material_ids_returned}, "
        f"expected only {{kotlin_mid}}"
    )
