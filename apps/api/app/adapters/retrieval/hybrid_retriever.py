"""HybridRetriever — orchestrator for dense + BM25 + rerank (Phase C / C4).

The retriever pipeline that C5 (``tools.py``) calls:

1. **Recall** — for each query, run dense (ANN) and BM25 in parallel via
   ``asyncio.gather``. R6 (embedder fails) and R5 (BM25 tokenises to
   empty) are absorbed here: a single failed query becomes an empty
   ranking, never propagates as an exception.
2. **Fuse** — flatten all per-query rankings into a single list and
   hand it to ``rrf_fuse`` (C3). RRF picks up dense + BM25 contributions
   uniformly without us having to pick a weighted α.
3. **Rerank** — optionally call ``BgeReranker.compute_scores`` on the
   Top-N (R10 truncates to 512) with the **original query** only
   (selection doc §6.5 — using a transformed query can shift the
   cross-encoder's distribution of relevance scores).

Why orchestrator ≠ per-path retriever
--------------------------------------
Per-path retrievers (C2 BM25, C2.1 Dense) are strict — they propagate
errors so bugs surface loudly at the seam. The orchestrator's job is
to absorb those errors under the R5/R6 "任一路失败不阻断" policy, so a
flaky embedder or offline reranker degrades the pipeline (less recall)
instead of crashing the run. This split keeps the per-path retrievers
easy to reason about in isolation while still meeting the production
SLO of "always return a result, even a small one".

Why gather with ``return_exceptions=True``
------------------------------------------
A single dense.recall raise would otherwise cancel the whole gather
and skip the BM25 path entirely. By absorbing each per-query exception
into the list, the BM25 ranking for the same query (and for every
other query) still runs. The trade-off: we lose the ability to
``return_exceptions=False`` and rely on ``gather``'s "fail-fast"
semantics, but the production policy explicitly says we don't want
fail-fast here.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from dataclasses import dataclass
from typing import Protocol

from app.adapters.retrieval.bm25_retriever import BM25Retriever
from app.adapters.retrieval.dense_retriever import DenseRetriever
from app.adapters.retrieval.rrf import DEFAULT_K, rrf_fuse
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.application.ports.material_repository import RetrievedChunk

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Hard caps — see selection doc §6.5 (R10) and §5.1 (latency budget).
# ---------------------------------------------------------------------------

# R10: reranker candidates > 512 are truncated. bge-reranker-v2-m3
# is ~100ms/pair on CPU; 512 pairs ≈ 51s which is already the upper
# bound of the latency budget. The selection doc mandates this cap.
MAX_RERANK_CANDIDATES = 512

# ``pool_top_n`` per-path retrieval size before fusion. Keeps the
# fused pool at <= 2 × pool_top_n per query; the rerank step then
# truncates again to MAX_RERANK_CANDIDATES.
DEFAULT_POOL_TOP_N = 50


# ---------------------------------------------------------------------------
# Per-stage timing — wall-clock ms per pipeline stage.
#
# Surfaced via ``HybridRetriever.last_timing`` after each call so the
# HTTP route (B6) can expose ``dense_ms / bm25_ms / rrf_ms / rerank_ms``
# to operators. ``elapsed_ms`` in the response is the route-level total
# (request in → JSON out); these four fields are the orchestrator's
# internal breakdown that explains where the time actually goes.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetrievalTiming:
    """Wall-clock milliseconds per retrieval stage.

    All fields default to ``0`` — a freshly-constructed
    ``HybridRetriever`` returns a zero-valued ``last_timing`` until
    its first ``recall_and_fuse`` / ``rerank`` call populates it.
    After ``recall_and_fuse``, ``dense_ms`` + ``bm25_ms`` + ``rrf_ms``
    reflect that call; after ``rerank``, the field of the same name
    reflects the rerank call (or 0 if rerank degraded under R5).
    """

    dense_ms: int = 0
    bm25_ms: int = 0
    rrf_ms: int = 0
    rerank_ms: int = 0


# ---------------------------------------------------------------------------
# Reranker Protocol — narrow surface so tests inject a fake without
# pulling FlagEmbedding in. Mirrors the shape of BgeReranker.
# ---------------------------------------------------------------------------


class _RerankerLike(Protocol):
    """Subset of BgeReranker the orchestrator needs.

    Returning ``[]`` for an empty input is the contract; both BgeReranker
    and fakes should honour it so the orchestrator can skip the
    ``if not passages: return []`` dance.
    """

    def compute_scores(self, query: str, passages: list[str]) -> list[float]: ...


# Re-typed alias so the constructor signature documents the surface.
Reranker = _RerankerLike


# ---------------------------------------------------------------------------
# Retriever
# ---------------------------------------------------------------------------


class HybridRetriever:
    """Orchestrates ``dense → bm25 → rrf → (rerank)``.

    Holds no per-call state. Same instance may be shared across actors
    in a LangGraph run; the per-path retrievers are stateless too, and
    the reranker is process-wide singleton in production
    (``default_reranker()``).

    Phase C / C8 tuning knobs
    -------------------------
    All four knobs are kwarg-controlled at construction or per-call:

    - ``rrf_k`` (constructor, default ``DEFAULT_K = 60``) — RRF
      denominator. Cormack 2009; 60 is the canonical default and the
      one the C7 eval baseline is calibrated against. Lowering this
      sharpens the top-1 contribution (good when dense + BM25 strongly
      agree) but amplifies rank noise; raising it smooths the curve
      toward a uniform mean. C8 sweeps this against the eval set.
    - ``pool_top_n`` (per-call, default ``DEFAULT_POOL_TOP_N = 50``) —
      per-path top-N before fusion. Larger values give RRF + reranker
      more candidates to choose from at the cost of recall latency.
      Sized so fused pool ≤ 100 per query, well under the R10
      ``MAX_RERANK_CANDIDATES = 512`` cap.
    - ``rerank top_k`` (per-call, default 10) — final top-K after
      reranking. The C7 recall@10 metric uses 10; bumping this loses
      the recall@k=10 contract (selection doc §6.11).
    - ``DenseRetriever.hnsw_ef_search`` (per-instance, default 100) —
      HNSW recall window. The selection doc's §6.3.1 default. Lower
      makes dense faster but loses recall; higher is a no-op past ~200
      for bge-m3.

    Selection doc references: §6.3.1 (HNSW ef_search), §6.5 (rerank
    candidates), §6.11 (recall@k = 0.80 floor).
    """

    def __init__(
        self,
        *,
        dense: DenseRetriever,
        bm25: BM25Retriever,
        reranker: Reranker | None = None,
        rrf_k: int = DEFAULT_K,
    ) -> None:
        self._dense = dense
        self._bm25 = bm25
        self._reranker = reranker
        self._rrf_k = rrf_k
        # Per-stage wall-clock for the most recent recall_and_fuse /
        # rerank pair (B6 observability — selection doc §6.7 latency
        # budget). Reset to zero on every recall_and_fuse call;
        # rerank updates only ``rerank_ms`` so callers can read it
        # even when they skip rerank.
        self.last_timing: RetrievalTiming = RetrievalTiming()

    # -------------------------------------------------------------- public

    async def recall_and_fuse(
        self,
        queries: list[str],
        scope: ScopeFilter,
        pool_top_n: int = DEFAULT_POOL_TOP_N,
    ) -> list[RetrievedChunk]:
        """Recall dense + BM25 for each query in parallel, fuse via RRF.

        Returns a single descending-by-RRF ranking with the
        ``rrf_score`` field populated. Empty when ``queries`` is empty
        or every per-query path returns nothing (R5/R6 fully degrade).

        The returned chunks are NEW frozen instances (dataclasses.replace
        inside ``rrf_fuse``) — callers may freely sort / mutate the
        returned list without affecting retriever state.
        """
        if not queries:
            self.last_timing = RetrievalTiming()
            return []

        # R6 / R5: 任一路失败不阻断. ``gather(return_exceptions=True)``
        # turns each per-query raise into an Exception in the result
        # list so the surviving paths still contribute. We then flatten
        # into ``rankings`` (one list per source) for RRF.
        t_dense = time.monotonic()
        dense_results = await asyncio.gather(
            *(self._dense.recall(q, scope, pool_top_n) for q in queries),
            return_exceptions=True,
        )
        dense_ms = int((time.monotonic() - t_dense) * 1000)

        t_bm25 = time.monotonic()
        bm25_results = await asyncio.gather(
            *(self._bm25.recall(q, scope, pool_top_n) for q in queries),
            return_exceptions=True,
        )
        bm25_ms = int((time.monotonic() - t_bm25) * 1000)

        rankings: list[list[RetrievedChunk]] = []
        dense_failures: list[tuple[int, BaseException]] = []
        bm25_failures: list[tuple[int, BaseException]] = []

        for i, r in enumerate(dense_results):
            if isinstance(r, BaseException):
                dense_failures.append((i, r))
                continue
            if r:
                rankings.append(list(r))
        for i, r in enumerate(bm25_results):
            if isinstance(r, BaseException):
                bm25_failures.append((i, r))
                continue
            if r:
                rankings.append(list(r))

        if dense_failures or bm25_failures:
            # Log with the per-query index so the trace points at the
            # exact retrieval_queries entry that failed. We don't
            # include the full query text in the log line (could be
            # long / sensitive) but the index narrows the operator
            # search to a handful of candidates.
            logger.warning(
                "hybrid recall: dense failures=%s bm25 failures=%s "
                "(fusing the surviving rankings only)",
                [(i, type(e).__name__) for i, e in dense_failures],
                [(i, type(e).__name__) for i, e in bm25_failures],
            )

        if not rankings:
            # Every path failed or returned empty — return [] so the
            # caller (C5 retrieval_runner) can surface an empty KB
            # block instead of a crash. Record timing even on the
            # empty path so operators see "dense+bm25 both failed"
            # vs "nothing matched" on the same dashboard row.
            self.last_timing = RetrievalTiming(
                dense_ms=dense_ms, bm25_ms=bm25_ms, rrf_ms=0, rerank_ms=0,
            )
            return []

        t_rrf = time.monotonic()
        fused = rrf_fuse(rankings, k=self._rrf_k)
        rrf_ms = int((time.monotonic() - t_rrf) * 1000)

        # Reset timing for this call. ``rerank_ms`` is owned by the
        # next ``rerank`` call (if any); it stays 0 until then so the
        # caller can distinguish "didn't run rerank" from "rerank was 0ms".
        self.last_timing = RetrievalTiming(
            dense_ms=dense_ms, bm25_ms=bm25_ms, rrf_ms=rrf_ms, rerank_ms=0,
        )
        return fused

    async def rerank(
        self,
        query: str,
        candidates: list[RetrievedChunk],
        top_k: int = 10,
    ) -> list[RetrievedChunk]:
        """Rerank ``candidates`` against ``query`` and return top_k.

        R5 — no reranker configured OR reranker call fails
        ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
        If ``self._reranker is None`` or ``compute_scores`` raises
        (model offline, OOM, etc.), we skip reranking and return
        ``candidates[:top_k]`` — the RRF ordering is the best we have
        without a reranker, and the doc says we degrade, not crash.

        R10 — too many candidates
        ~~~~~~~~~~~~~~~~~~~~~~~~~
        ``candidates`` > ``MAX_RERANK_CANDIDATES`` (512) → truncate to
        the head (RRF ordering, so the most-confident chunks get
        reranked) and log a warning so ops can investigate whether the
        caller should tighten its ``pool_top_n``.

        The original query only
        ~~~~~~~~~~~~~~~~~~~~~~~~
        The cross-encoder was trained on raw queries; passing a
        rewritten / translated / paraphrased query can shift its
        relevance distribution. We accept ``query`` as the only input
        — the C5 caller is responsible for handing the *original*
        actor's retrieval query (selection doc §6.5).
        """
        if not candidates:
            return []

        if top_k <= 0:
            return []

        # R10: truncate before the (expensive) cross-encoder call.
        work = candidates
        if len(work) > MAX_RERANK_CANDIDATES:
            logger.warning(
                "rerank: candidates=%d > MAX=%d, truncating to head",
                len(work), MAX_RERANK_CANDIDATES,
            )
            work = work[:MAX_RERANK_CANDIDATES]

        # R5: reranker disabled → use RRF ordering. Record 0 ms so
        # operators see "rerank skipped" distinctly from "rerank ran
        # but took 0 ms" (the latter is impossible at any non-trivial
        # pool size, so 0 = skipped).
        if self._reranker is None:
            self.last_timing = dataclasses.replace(self.last_timing, rerank_ms=0)
            return candidates[:top_k]

        # Time only the actual cross-encoder work — truncations,
        # degrade-fast checks, and result-building are cheap (<1 ms)
        # and not part of the "rerank is the bottleneck" story.
        t_rerank = time.monotonic()
        try:
            scores = self._reranker.compute_scores(query, [c.content_md for c in work])
        except Exception as e:  # noqa: BLE001 — degrade-by-policy
            logger.warning(
                "rerank: compute_scores failed (%s); falling back to RRF ordering",
                e,
            )
            self.last_timing = dataclasses.replace(self.last_timing, rerank_ms=0)
            return candidates[:top_k]

        # ``compute_scores`` contract: one score per input passage, in
        # the same order. Defensive length check catches a buggy
        # implementation without crashing the whole request.
        if len(scores) != len(work):
            logger.warning(
                "rerank: score length=%d mismatch with candidates=%d; "
                "falling back to RRF ordering",
                len(scores), len(work),
            )
            self.last_timing = dataclasses.replace(self.last_timing, rerank_ms=0)
            return candidates[:top_k]

        rerank_ms = int((time.monotonic() - t_rerank) * 1000)

        # Build a NEW list of frozen chunks carrying ``rerank_score``.
        # ``RetrievedChunk`` is frozen, so ``dataclasses.replace`` is the
        # only correct way to attach the score — direct assignment
        # would raise FrozenInstanceError.
        scored = [
            dataclasses.replace(c, rerank_score=s)
            for c, s in zip(work, scores)
        ]
        # Sort by rerank_score descending; ties keep RRF order (stable).
        scored.sort(key=lambda c: c.rerank_score or float("-inf"), reverse=True)
        self.last_timing = dataclasses.replace(self.last_timing, rerank_ms=rerank_ms)
        return scored[:top_k]


__all__ = [
    "HybridRetriever",
    "Reranker",
    "RetrievalTiming",
    "DEFAULT_POOL_TOP_N",
    "MAX_RERANK_CANDIDATES",
]