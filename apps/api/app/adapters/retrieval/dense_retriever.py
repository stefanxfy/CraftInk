"""DenseRetriever — ANN-path recall for the hybrid retriever (Phase C / C2.1).

The dense side of the hybrid pipeline: embed a query with the
configured ``Embedder`` (bge-m3 in prod, 1024-dim L2-normalised),
execute ``SET LOCAL hnsw.ef_search = 100`` to widen the HNSW recall
window, then call ``MaterialRepository.search_chunks_by_vector`` for
the top-``N`` nearest ``RetrievedChunk``s ordered by ascending cosine
distance.

Why we expose ``AsyncSession`` here
-----------------------------------
``SET LOCAL hnsw.ef_search = N`` is a *transaction-local* GUC — it
only takes effect inside a SQL transaction and resets at COMMIT. The
cleanest place to apply it is right before the ANN query, in the same
session / transaction the repo is using. Hiding this behind a
``MaterialRepository`` method would either force the port to expose
a session-like seam or require ``MaterialRepositoryImpl`` to open a
nested transaction per call (and the latter would be wrong for
already-transactional callers like the LangGraph tool runner).

Trade-off: the retriever now imports ``sqlalchemy`` and takes a
session. This is acceptable because:

- The session is the *call site's* session (e.g. the per-run
  ``AsyncSession`` opened by the LangGraph tool), not a
  long-lived one the retriever owns. R7 (concurrent use) is the
  caller's responsibility — they are already required to scope a
  session per request to avoid cross-talk between graph actors.
- R5 (reranker fails) and R6 (embedder fails) both degrade at this
  retriever, so the hybrid caller (C4) can keep R5/R6
  ``任一路失败不阻断`` semantics with one try/except per retriever.

Shape contracts (M9 + L1 lessons from the Phase A/B self-audit)
--------------------------------------------------------------
- ``vec.dim == embedder.dimension`` — *raises* on mismatch. A 1023
  or 1025-dim vector reaching the pgvector HNSW would be a silent
  storage corruption in waiting; the assert is the cheap
  defence.
- NaN — *raises* on any NaN component. ``pgvector`` happily stores
  NaNs; cosine_distance on NaN is undefined and the whole ranking
  becomes garbage. Raise so the caller's R6 degrade path can fall
  back to BM25-only.
- L2 normalisation — *warns* (not raise) when ``|v|`` deviates from
  1.0 by more than 1 %. FlagEmbedding bge-m3 normalises internally
  but a swapped embedder (e.g. a non-normalising model) would still
  return a vector and the cosine ranking would silently be wrong.
  The warning is the trip-wire (per the L1 lesson: trust + verify).
"""
from __future__ import annotations

import logging
import math
import uuid
from typing import Iterable, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.knowledge.embedding_service import Embedder
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.application.ports.material_repository import RetrievedChunk

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# L2 helpers (kept private — the embedder is the source of truth, these are
# verification only).
# ---------------------------------------------------------------------------


def _l2_norm(vec: Iterable[float]) -> float:
    return math.sqrt(sum(x * x for x in vec))


def _has_nan(vec: Iterable[float]) -> bool:
    """NaN != NaN — the canonical float NaN check. Catches any
    ``float('nan')`` a misbehaving embedder might emit."""
    return any(v != v for v in vec)


# ---------------------------------------------------------------------------
# Retriever
# ---------------------------------------------------------------------------


class DenseRetriever:
    """ANN-path retriever. Stateless w.r.t. the query, but holds a
    reference to the *caller-provided* ``AsyncSession`` (so
    ``SET LOCAL`` and the ANN query share a transaction)."""

    def __init__(
        self,
        session: AsyncSession,
        repo: "MaterialRepository",
        embedder: Embedder,
        *,
        hnsw_ef_search: int = 100,
    ) -> None:
        self._session = session
        self._repo = repo
        self._embedder = embedder
        self._hnsw_ef_search = hnsw_ef_search

    async def recall(
        self,
        query: str,
        scope: ScopeFilter,
        top_n: int = 50,
    ) -> list[RetrievedChunk]:
        """Return up to ``top_n`` ANN-nearest chunks for ``query`` in ``scope``.

        R6 — embedder offline
        ~~~~~~~~~~~~~~~~~~~~~
        If ``embedder.embed`` raises (model load failure, OOM, network
        for a remote model, etc.), the dense path returns ``[]`` and
        the warning is logged. The hybrid caller (C4) sees the empty
        ranking and falls back to BM25-only.

        Shape contract (M9 / L1)
        ~~~~~~~~~~~~~~~~~~~~~~~~
        Mismatch / NaN **raise**; bad L2 norm **warns**. See module
        docstring for the rationale on each.

        R2 — scope (revised 2026-08-05)
        ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
        ``scope.to_material_id_list()`` passes ``None`` or ``[]``
        through; the repo treats both as "no constraint" (whole-corpus
        via ``if material_ids:`` short-circuit). ``[]`` does NOT yield
        zero rows — see scope_filter.py module docstring.

        R3 — HNSW recall window
        ~~~~~~~~~~~~~~~~~~~~~~~
        ``SET LOCAL hnsw.ef_search = 100`` widens the HNSW candidate
        set from the default 40 to 100 (selection doc §6.3.1), and
        ``SET LOCAL hnsw.iterative_scan = strict_order`` makes HNSW
        re-search (widening ef_search) when a WHERE filter leaves too
        few candidates to fill LIMIT (§6.3 P4 — the real fix for
        mid-scope recall drops). Both are *per-query* GUCs that reset
        at the next COMMIT, so other queries in the same session are
        not affected. On small corpora the planner picks a seq scan
        and both GUCs are no-ops (only HNSW Index Scan honours them).
        """
        # R6: embedder offline → degrade (do not raise, hybrid has
        # BM25 to fall back on).
        try:
            vectors = self._embedder.embed([query])
        except Exception as e:
            logger.warning(
                "dense recall: embedder failed (%s); dense returns empty",
                e,
            )
            return []
        if not vectors:
            logger.warning("dense recall: embedder returned empty vector list")
            return []
        vec = vectors[0]

        # Shape contracts — raise on the load-bearing ones.
        if len(vec) != self._embedder.dimension:
            raise ValueError(
                f"dense recall: embedder dim mismatch "
                f"(got {len(vec)}, expected {self._embedder.dimension})"
            )
        if _has_nan(vec):
            raise ValueError("dense recall: embedder returned NaN component")

        # L2 norm — warn (not raise) so a swapped, non-normalising
        # embedder degrades loudly but doesn't take the request down.
        norm = _l2_norm(vec)
        if abs(norm - 1.0) > 0.01:
            logger.warning(
                "dense recall: vec not L2-normalised (|v|=%.4f); "
                "cosine ranking will be off",
                norm,
            )

        # R3: widen HNSW recall window for the per-query transaction.
        # ``SET LOCAL`` is a no-op outside a transaction — we let
        # any ``InterfaceError`` propagate so the caller knows the
        # session is misconfigured (silent failure here would mask a
        # whole class of "why is recall@10 so low?" bugs).
        #
        # NB: PostgreSQL's ``SET`` family are *utility* commands and do
        # NOT accept bind-parameter placeholders — ``SET LOCAL x = $1``
        # raises a syntax error (``syntax error at or near "$1"``), which
        # aborts the transaction and cascades to every later query on the
        # same session (BM25 included). ``hnsw_ef_search`` is a
        # caller-controlled ``int`` (constructor default 100); we coerce
        # to ``int`` and inline the literal. No injection surface: an
        # ``int()`` of a non-int raises here, never reaching the DB.
        ef = int(self._hnsw_ef_search)
        await self._session.execute(text(f"SET LOCAL hnsw.ef_search = {ef}"))

        # §6.3 P4 第 4 条:iterative_scan 让 HNSW 在 WHERE 过滤(scope +
        # archived 排除)后候选不足 LIMIT 时反复扩大搜索补齐,防中等 scope
        # 召回不足。实装进度 2/4:第 1 条版本断言省略——项目锁 pgvector
        # 0.8.5(≥0.7,支持此参数);第 3 条小-scope 顺序扫描是 planner 自动
        # 行为,无需代码(§6.3.1)。此 GUC 只对 HNSW Index Scan 生效,顺序
        # 扫描时被忽略(实测:计划与耗时与不加一致);当前 corpus 走顺序
        # 扫描,加了是空操作,corpus 长到几千+中等 scope 走 HNSW 时才生效。
        await self._session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))

        # R2: pass through ScopeFilter unchanged — repo handles
        # None vs [] semantics.
        rows = await self._repo.search_chunks_by_vector(
            vec,
            material_ids=scope.to_material_id_list(),
            limit=top_n,
        )
        # Repo already orders by ascending cosine distance; list
        # order is the rank the RRF fusion will read.
        return list(rows)


# ---------------------------------------------------------------------------
# Narrow Protocol — only declares the surface this retriever needs.
# Mirrors the structure used in ``bm25_retriever.py`` so tests can
# inject a fake without depending on the concrete impl.
# ---------------------------------------------------------------------------


class _DenseRepoLike(Protocol):
    async def search_chunks_by_vector(
        self,
        query_vec: list[float],
        *,
        material_ids: list[uuid.UUID] | None = None,
        limit: int = 10,
    ) -> list[RetrievedChunk]: ...


# Re-typed alias so the constructor signature documents the surface.
MaterialRepository = _DenseRepoLike


__all__ = ["DenseRetriever"]
