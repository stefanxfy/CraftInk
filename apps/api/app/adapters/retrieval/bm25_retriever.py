"""BM25Retriever — keyword-path recall for the hybrid retriever (Phase C / C2).

The BM25 side of the hybrid pipeline: tokenise a query with jieba, hand
the tokens to ``MaterialRepository.search_bm25`` (which already applies
the ``df < 2`` filter and per-token IDF / length normalisation — see
selection doc §4.3.4 / §4.3.5), and return the top-``N`` ``RetrievedChunk``s
ordered by descending BM25 score.

The repository treats ``material_ids=None`` and ``material_ids=[]``
**identically** (both → whole-corpus; the repo's ``if material_ids:``
short-circuit). We pass the ScopeFilter through unchanged —
``to_material_id_list()`` preserves ``None`` vs ``()`` at the object
level, but both retrieve the whole corpus (product decision 2026-08-05;
see scope_filter.py module docstring).

Why a thin wrapper
------------------
The BM25 retriever exists separately from ``search_bm25`` so the
HybridRetriever (C4) can hold a uniform ``{dense, bm25, rerank}``
pipeline. It also gives us a single seam to log + R1-degrade the
"all stopwords" case, and to surface a clean R2 warning when the
scope is internally inconsistent (exclude ∩ include is non-empty).

The retriever itself holds no state — ``recall`` is safe to call
concurrently from multiple actors sharing one instance (per the
``跨状态`` line of the Phase A/B self-audit 5-问 checklist).
"""
from __future__ import annotations

import logging
import uuid
from typing import Protocol

from app.adapters.knowledge.bm25_tokeniser import tokenise_for_bm25
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.application.ports.material_repository import RetrievedChunk

logger = logging.getLogger(__name__)


class BM25Retriever:
    """Keyword-path retriever. Stateless; safe to share across actors."""

    def __init__(self, repo: "MaterialRepository") -> None:
        self._repo = repo

    async def recall(
        self,
        query: str,
        scope: ScopeFilter,
        top_n: int = 50,
    ) -> list[RetrievedChunk]:
        """Return up to ``top_n`` BM25-scored chunks for ``query`` in ``scope``.

        R1 — all-stopwords query
        ~~~~~~~~~~~~~~~~~~~~~~~~
        If jieba + the merged HIT/Baidu stop-word table reduce the query
        to an empty token list, the inverted index can't help — we
        return ``[]`` and log a warning. The hybrid caller (C4) will
        then see an empty BM25 ranking and rely on the dense path
        alone. Returning a *false* empty (e.g. silently dropping the
        query) would mask this R1 case and the dense path would carry
        the query alone, which is fine — but the warning is what tells
        ops "this query is essentially unsearchable in BM25".

        R2 — strict scope
        ~~~~~~~~~~~~~~~~~
        ``scope.to_material_id_list()`` preserves ``None`` vs ``[]``
        so the repo's SQL dispatches correctly (whole-corpus vs.
        zero-row short-circuit). If the scope has an exclude ∩
        include overlap (``has_excluded_in_scope()`` is True) we log a
        warning so the caller can choose to short-circuit; the retriever
        still passes the scope through so the repo's own behaviour is
        unchanged.
        """
        # Tokenise first so an all-stopwords query never even touches
        # the DB. ``tokenise_for_bm25`` already filters the 1642-word
        # stop-word list (哈工大 + 百度 merged, see
        # ``bm25_tokeniser._load_stopwords``); an empty result here
        # means every query term was filtered.
        tokens = tokenise_for_bm25(query)
        if not tokens:
            logger.warning(
                "BM25 recall: query tokenised to empty (all stopwords/df<2): %r",
                query,
            )
            return []

        # R2 diagnostic: surface a "this scope is internally inconsistent"
        # warning so callers (and ops dashboards) see it, but still
        # delegate to the repo for the authoritative behaviour.
        if scope.has_excluded_in_scope():
            logger.warning(
                "BM25 recall: scope has exclude-in-include overlap; "
                "effective scope is empty. query=%r scope=%r",
                query,
                scope,
            )

        rows = await self._repo.search_bm25(
            tokens,
            material_ids=scope.to_material_id_list(),
            limit=top_n,
        )
        # ``search_bm25`` is already ordered by descending BM25 score,
        # so the list order is the rank the RRF fusion will read.
        return list(rows)


# ---------------------------------------------------------------------------
# Protocol so tests can inject a fake without depending on the concrete
# MaterialRepository implementation. Mirrors the structure of the
# application-layer ``MaterialRepository`` Protocol but only declares the
# method this retriever needs (keeps the test surface narrow).
# ---------------------------------------------------------------------------


class _BM25RepoLike(Protocol):
    async def search_bm25(
        self,
        query_tokens,
        *,
        material_ids: list[uuid.UUID] | None = None,
        limit: int = 50,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> list[RetrievedChunk]: ...


# Re-typed alias so the constructor signature documents the surface.
MaterialRepository = _BM25RepoLike


__all__ = ["BM25Retriever"]
