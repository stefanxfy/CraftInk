"""Standalone retrieval HTTP routes (Phase C / C5+).

``POST /search`` exposes the **production** ``HybridRetriever`` (dense +
BM25 + reranker) as a public HTTP endpoint. It is the same retriever
instance shape the LangGraph state_graph wires for ``full_inject=False``
tasks ([state_graph.py:317-338](state_graph.py#L317)) — only the
construction site differs (per-request here, per-task there).

Why a standalone endpoint, not just smoke tests
-----------------------------------------------
Phase C ships three layers of verification:

1. ``tests/unit/test_hybrid_retrieval_e2e_smoke.py`` — fakes only, every
   commit.
2. ``tests/integration/test_hybrid_retrieval_e2e.py`` — live PG +
   FlagEmbedding, default skip.
3. **This endpoint** — live PG + live FlagEmbedding + real HTTP, run by
   a curl-style script (``scripts/e2e_phase_c_real.py``).

Layer (3) is the only one that proves the **HTTP seam** itself: that the
route composes the same retriever that the state_graph uses, that the
per-request session lifecycle works end-to-end, and that the response
shape matches what external callers (R3 / R4 features in the future)
will consume. It also doubles as the R3 主题检索 / R4 对话问答
operator-facing debug surface.

No mock — every dependency is the real production object.
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.retrieval.bge_reranker import default_reranker
from app.adapters.retrieval.bm25_retriever import BM25Retriever
from app.adapters.retrieval.dense_retriever import DenseRetriever
from app.adapters.retrieval.hybrid_retriever import (
    DEFAULT_POOL_TOP_N,
    HybridRetriever,
)
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.application.ports.material_repository import RetrievedChunk
from app.infrastructure.db.session import get_session

logger = logging.getLogger(__name__)

router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic models — request / response
# ---------------------------------------------------------------------------


class ScopeBody(BaseModel):
    """Mirrors ``ScopeFilter`` JSON for the HTTP layer.

    ``None`` or an empty list on a field both mean "do not constrain
    this dimension" (whole-corpus). They are NOT distinguished at
    retrieval — ``material_ids=[]`` retrieves the whole corpus, same
    as omitting the field (product decision 2026-08-05; see
    ScopeFilter docstring).
    """

    material_ids: list[uuid.UUID] | None = None
    exclude_material_ids: list[uuid.UUID] | None = None
    directory_ids: list[uuid.UUID] | None = None
    tags: list[str] | None = None
    memory_types: list[str] | None = None
    code_symbols: list[str] | None = None

    def to_scope_filter(self) -> ScopeFilter:
        """Convert to the production frozen ScopeFilter.

        Empty list → ``()`` (strict-empty); None → ``None`` (unset);
        non-empty → ``tuple(...)``.
        """

        def _coerce(v: list[Any] | None) -> tuple[Any, ...] | None:
            if v is None:
                return None
            return tuple(v)

        return ScopeFilter(
            material_ids=_coerce(self.material_ids),
            exclude_material_ids=_coerce(self.exclude_material_ids),
            directory_ids=_coerce(self.directory_ids),
            tags=_coerce(self.tags),
            memory_types=_coerce(self.memory_types),
            code_symbols=_coerce(self.code_symbols),
        )


class SearchRequest(BaseModel):
    """Body of ``POST /retrieval/search``.

    ``queries`` is a list because the production runner receives the
    actor's emitted ``retrieval_queries`` (potentially >1) as a list —
    we keep the same shape so test + prod are consistent.
    """

    queries: list[str] = Field(min_length=1, max_length=10)
    top_k: int = Field(default=10, ge=1, le=100)
    pool_top_n: int = Field(default=DEFAULT_POOL_TOP_N, ge=1, le=500)
    use_rerank: bool = True
    scope: ScopeBody | None = None


class ChunkOut(BaseModel):
    rank: int
    chunk_id: uuid.UUID
    material_id: uuid.UUID
    ordinal: int
    content_md: str
    distance: float | None = None
    rrf_score: float
    rerank_score: float | None = None


class SearchResponse(BaseModel):
    queries: list[str]
    chunks: list[ChunkOut]
    used_rerank: bool
    pool_top_n: int
    elapsed_ms: int
    # Per-stage wall-clock (selection doc §6.7 / B6). All four fields
    # are populated by ``HybridRetriever.last_timing`` after the
    # ``recall_and_fuse`` + ``rerank`` calls below. ``elapsed_ms`` is
    # the route-level total (request in → JSON out); the four fields
    # here are the orchestrator's internal breakdown so operators can
    # answer "where did the time go?" without re-running with tracing.
    dense_ms: int = 0
    bm25_ms: int = 0
    rrf_ms: int = 0
    rerank_ms: int = 0
    stats: dict[str, int]


# ---------------------------------------------------------------------------
# The endpoint
# ---------------------------------------------------------------------------


def _build_retriever(session: AsyncSession) -> HybridRetriever:
    """Construct a HybridRetriever with the **production** wiring.

    Identical to the full_inject=False branch in state_graph.run_reflection_graph
    ([state_graph.py:317-338](state_graph.py#L317)). If this drifts, that's
    a bug — the HTTP path must use the same retriever shape the LangGraph
    runner uses, or its results don't reflect what real tasks see.
    """
    # Lazy imports mirror state_graph: avoid loading FlagEmbedding at
    # module-import time for endpoints that don't need retrieval.
    from app.adapters.knowledge.embedding_service import EmbeddingService

    embedder = EmbeddingService.default()
    if embedder is None:
        # Single-source-of-truth error: the route cannot run without an
        # embedder, and the only place one is registered is
        # ``worker_process_init`` (see app/infrastructure/celery/app.py).
        # The HTTP server process must have called the same init at
        # startup, otherwise the operator has a misconfigured deployment.
        raise RuntimeError(
            "no default embedder registered; "
            "EmbeddingService.set_default(BgeM3Embedder()) must run "
            "before this endpoint is hit (see app/infrastructure/celery/app.py)"
        )

    repo = MaterialRepositoryImpl(session)
    return HybridRetriever(
        dense=DenseRetriever(session, repo, embedder),
        bm25=BM25Retriever(repo),
        reranker=default_reranker(),
    )


@router.post("/search")
async def search(
    body: SearchRequest, session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """Run the production HybridRetriever against ``body.queries``.

    No mocks, no intermediate handlers. The same retriever instance
    shape the LangGraph runner uses is built here from the per-request
    ``AsyncSession`` + the process-wide default embedder + reranker.

    Returns the reranked Top-K (or RRF Top-K when ``use_rerank=False``)
    with score diagnostics so callers can verify the recall / rerank
    contract without parsing log lines.
    """
    started = time.monotonic()

    # Mirror state_graph: full_inject-style empty-query short-circuit.
    # We don't lower the response to "" here (this is a debug endpoint,
    # not the actor-facing tool), but we skip the work entirely.
    if not any(q.strip() for q in body.queries):
        return {
            "data": {
                "queries": body.queries,
                "chunks": [],
                "used_rerank": body.use_rerank,
                "pool_top_n": body.pool_top_n,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "stats": {
                    "dense_recall_count": 0,
                    "bm25_recall_count": 0,
                    "merged_count": 0,
                    "returned_count": 0,
                    "archived_materials_in_scope": 0,
                },
            }
        }

    scope = body.scope.to_scope_filter() if body.scope else ScopeFilter()
    retriever = _build_retriever(session)

    # Pre-flight archived-material count for stats (R-archive observability).
    # The retrieval SQL itself filters ARCHIVED rows out; this number is the
    # upper bound on how many candidates were excluded — surfaces whether the
    # archive pipeline is alive without an extra per-material probe.
    repo_for_stats = MaterialRepositoryImpl(session)
    archived_in_scope = await repo_for_stats.count_archived_materials(
        list(scope.material_ids) if scope.material_ids else None
    )

    # R5/R6 absorb — HybridRetriever itself handles dense / bm25 / rerank
    # failures (degrade to surviving rankings / RRF ordering). The endpoint
    # reflects whatever the retriever returned; callers should not assume
    # dense succeeded just because they got a 200.
    pool = await retriever.recall_and_fuse(
        body.queries, scope, pool_top_n=body.pool_top_n,
    )

    if body.use_rerank and pool:
        # Selection doc §6.5: rerank uses the ORIGINAL first query only.
        ranked = await retriever.rerank(body.queries[0], pool, top_k=body.top_k)
        # ``rerank`` degrades silently under R5 (no reranker configured, or
        # ``compute_scores`` raised — e.g. the transformers/FlagEmbedding
        # version mismatch that broke bge-reranker-v2-m3). When it
        # degrades it returns the RRF-ordered ``candidates[:top_k]``
        # WITHOUT attaching ``rerank_score``. Derive ``used_rerank`` from
        # whether scores are actually present, so the response never
        # claims reranking happened when it didn't (that lie is exactly
        # what masked the reranker being silently broken for weeks).
        used_rerank = bool(ranked) and any(
            c.rerank_score is not None for c in ranked
        )
    else:
        ranked = pool[: body.top_k]
        used_rerank = False

    elapsed_ms = int((time.monotonic() - started) * 1000)

    # Stats — exposed so the e2e script can verify dense + BM25 both
    # actually fired (not silently empty due to mis-scope).
    stats = _summarise_stats(pool, body.queries)
    stats["archived_materials_in_scope"] = archived_in_scope

    # Per-stage timing from the orchestrator (B6). Read AFTER both
    # recall_and_fuse + rerank so rerank_ms is populated when rerank
    # ran; reading before rerank would lose the rerank contribution.
    timing = retriever.last_timing

    return {
        "data": SearchResponse(
            queries=body.queries,
            chunks=[_chunk_to_out(rank=i + 1, c=c) for i, c in enumerate(ranked)],
            used_rerank=used_rerank,
            pool_top_n=body.pool_top_n,
            elapsed_ms=elapsed_ms,
            dense_ms=timing.dense_ms,
            bm25_ms=timing.bm25_ms,
            rrf_ms=timing.rrf_ms,
            rerank_ms=timing.rerank_ms,
            stats=stats,
        ).model_dump(mode="json")
    }


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _chunk_to_out(*, rank: int, c: RetrievedChunk) -> ChunkOut:
    return ChunkOut(
        rank=rank,
        chunk_id=c.chunk_id,
        material_id=c.material_id,
        ordinal=c.ordinal,
        content_md=c.content_md,
        distance=c.distance,
        rrf_score=c.rrf_score,
        rerank_score=c.rerank_score,
    )


def _summarise_stats(
    pool: list[RetrievedChunk], queries: list[str]
) -> dict[str, int]:
    """Count chunks that came from each path.

    ``distance`` is set by dense recall (or by a later dense pass when
    ``rrf_fuse`` merges dual-source chunks); ``bm25_score`` is set by BM25
    recall (or by a later BM25 pass during merge — see rrf.py for the
    first-seen-wins-with-supplementation contract). We count BM25
    participation by ``bm25_score is not None`` so the dual-source case
    (BM25 fired AND dense fired for the same chunk) is correctly credited
    to BOTH paths. Previously we used ``distance is None and rrf_score > 0``
    which only counted BM25-only chunks and silently reported 0 when BM25
    hits overlapped with dense hits (a fail-soft lie).
    """
    dense_count = sum(1 for c in pool if c.distance is not None)
    bm25_count = sum(1 for c in pool if c.bm25_score is not None)
    return {
        "queries_count": len(queries),
        "dense_recall_count": dense_count,
        "bm25_recall_count": bm25_count,
        "merged_count": len(pool),
    }


__all__ = ["router"]
