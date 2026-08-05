"""Reciprocal Rank Fusion (RRF) — Phase C / C3.

The hybrid retriever (C4) collects a ``list[list[RetrievedChunk]]``
(one ranking per source — dense ANN, BM25 keyword, future sparse /
cross-encoder, etc.) and feeds them to ``rrf_fuse`` to produce a single
unified ranking.

Why RRF and not a weighted score blend
--------------------------------------
The dense (cosine) and BM25 scores are on **incompatible scales and
distributions** — cosine is in ``[0, 2]`` for normalised vectors (small
range), BM25 is unbounded and varies wildly with corpus stats
(`avg_doc_len`, `df`). A linear ``α·cosine + (1−α)·bm25`` blend would
require hand-tuned α per corpus and breaks under any drift (new
material, bm25 df changes). RRF uses **rank position only** — no score
calibration needed — which is what makes it work out-of-the-box across
heterogeneous retrievers (see Cormack et al. 2009, "Reciprocal Rank
Fusion outperforms Condorcet and individual Rank Learning Methods").

Formula
-------
For each chunk :math:`d` that appears in any ranking:

.. math::

    \\text{rrf\\_score}(d) = \\sum_{r \\in \\text{rankings}} \\frac{1}{k + \\text{rank}_r(d)}

The constant :math:`k` (default 60) smooths the contribution of
low-ranked hits; the original paper finds ``k=60`` robust across
diverse test collections and is the value recommended by the selection
doc §6.4.

Implementation notes
--------------------
- A chunk may appear multiple times **within the same ranking** (e.g.
  if the BM25 retriever returns duplicates — see [[search_bm25]]
  bounds); we only credit the **best (lowest) rank** within each
  ranking, so duplicates don't artificially inflate the score. Across
  different rankings we accumulate, which is the whole point of RRF.
- The function is **pure**: no I/O, no mutation. Each output chunk is a
  new frozen instance produced by ``dataclasses.replace`` (the original
  ``RetrievedChunk`` is frozen, so we can't mutate ``rrf_score`` in
  place). The first-seen instance is kept as the canonical carrier of
  the chunk's metadata; later duplicates are discarded in favour of the
  first one.
- Sort is stable: equal scores keep the order chunks were inserted
  into the dict, which mirrors the iteration order across rankings
  (dense first, then BM25 in the C4 caller).
"""
from __future__ import annotations

import dataclasses
import uuid

from app.application.ports.material_repository import RetrievedChunk

# Default k from the original Cormack et al. 2009 paper + selection doc
# §6.4. Overridable for the rare case where a smaller corpus wants a
# different smoothing (e.g. k=10 if rankings are typically <5 chunks).
DEFAULT_K = 60

# Hard ceiling on input rankings length — defensive guard against a
# buggy caller passing a ranking with millions of entries (e.g. an
# unbounded BM25 result). Above this the math is still correct but
# the dict + replace loop gets quadratic in chunk IDs and becomes
# silent perf footgun. The C4 HybridRetriever enforces its own
# ``pool_top_n=50`` well below this; this is the belt-and-braces.
_MAX_RANKING_LEN = 4096


def rrf_fuse(
    rankings: list[list[RetrievedChunk]],
    k: int = DEFAULT_K,
) -> list[RetrievedChunk]:
    """Fuse ``rankings`` into a single ranking by Reciprocal Rank Fusion.

    Parameters
    ----------
    rankings:
        One list per retriever source. Each inner list is ordered from
        best to worst (rank 1 = best). A chunk appearing in multiple
        lists accumulates RRF contributions from each.
    k:
        Smoothing constant; must be ``> 0``. ``k=60`` is the
        literature-recommended default and the value the selection
        doc §6.4 mandates.

    Returns
    -------
    list[RetrievedChunk]
        Single ranking sorted by descending RRF score. Each chunk's
        ``rrf_score`` field is populated with the fused score.
        Empty when ``rankings`` is empty or every ranking is empty.

    Raises
    ------
    ValueError
        If ``k <= 0`` (negative or zero smoothing is not a meaningful
        RRF configuration — the score would diverge at rank=1).
    """
    if k <= 0:
        raise ValueError(f"RRF k must be positive, got {k}")

    if not rankings:
        return []

    # ``fused`` maps chunk_id → (cumulative_score, first_seen_chunk).
    # The first-seen chunk wins ties on metadata (later duplicates are
    # discarded) so downstream code reading e.g. ``content_md`` sees the
    # same value no matter which source surfaced the chunk first.
    fused: dict[uuid.UUID, tuple[float, RetrievedChunk]] = {}

    for r_idx, ranking in enumerate(rankings):
        if not ranking:
            continue
        if len(ranking) > _MAX_RANKING_LEN:
            # Defensive truncation — silent footgun otherwise. We log
            # to the package logger because raising would mask a more
            # interesting retriever bug downstream.
            import logging

            logging.getLogger(__name__).warning(
                "RRF: ranking[%d] has %d entries (cap=%d); truncating",
                r_idx, len(ranking), _MAX_RANKING_LEN,
            )
            ranking = ranking[:_MAX_RANKING_LEN]

        # ``enumerate(start=1)`` gives strictly ascending ranks, so the
        # first sighting of a chunk_id within this ranking IS its best
        # rank — no need to track min-rank. ``seen_in_ranking`` blocks
        # duplicates from double-crediting within the same source.
        seen_in_ranking: set[uuid.UUID] = set()
        for rank, chunk in enumerate(ranking, start=1):
            if chunk.chunk_id in seen_in_ranking:
                continue
            seen_in_ranking.add(chunk.chunk_id)
            contribution = 1.0 / (k + rank)
            if chunk.chunk_id in fused:
                old_score, canonical = fused[chunk.chunk_id]
                # Preserve BM25 lineage: when a chunk is also surfaced via
                # the BM25 path (this iteration's chunk has bm25_score) but
                # the canonical (first-seen, e.g. dense) does not, copy the
                # BM25 score onto the canonical via dataclasses.replace.
                # Without this, the route's `_summarise_stats` cannot tell
                # BM25-only-vs-dual-source apart: dual-source chunks lose
                # bm25_score during fusion and get miscounted as "dense-only"
                # → bm25_recall_count silently reports 0 even when BM25 fired
                # (a fail-soft lie, same shape as the rerank silent degrade).
                # Same logic in reverse: if BM25 came first and dense now
                # supplements, keep the dense distance that this chunk carries.
                merged_canonical = canonical
                if chunk.bm25_score is not None and canonical.bm25_score is None:
                    merged_canonical = dataclasses.replace(
                        merged_canonical, bm25_score=chunk.bm25_score,
                    )
                if chunk.distance is not None and canonical.distance is None:
                    merged_canonical = dataclasses.replace(
                        merged_canonical, distance=chunk.distance,
                    )
                fused[chunk.chunk_id] = (old_score + contribution, merged_canonical)
            else:
                fused[chunk.chunk_id] = (contribution, chunk)

    if not fused:
        return []

    # Sort by score descending; Python's sort is stable, so equal-score
    # chunks retain their dict-insertion order (which is dense → bm25
    # iteration order in the C4 caller — a sensible tie-break for the
    # most common case).
    ordered_ids = sorted(
        fused.items(), key=lambda kv: (-kv[1][0],),  # by score desc
    )
    return [
        dataclasses.replace(chunk, rrf_score=score)
        for _chunk_id, (score, chunk) in ordered_ids
    ]


__all__ = ["rrf_fuse", "DEFAULT_K"]