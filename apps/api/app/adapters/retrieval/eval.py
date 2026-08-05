"""Retrieval evaluator — Phase C / C7.

Computes retrieval quality metrics (hit_rate@k, recall@k, MRR) for the
hybrid retriever pipeline over a fixed (query, expected_chunk_ids) eval
set. Threshold-driven: ``EvalReport.meets_threshold(recall_at_k=X)``
returns whether the run cleared the project's recall@10 ≥ 0.80 gate
(selection doc §6.11).

Why self-contained (not LlamaIndex RetrieverEvaluator)
------------------------------------------------------
The plan calls out LlamaIndex's ``RetrieverEvaluator`` as the
reference implementation. We deliberately ship a pure-Python version
because:

- LlamaIndex pulls in ``torch`` + ``transformers`` + ``nltk`` + a dozen
  spacy / networkx siblings that the project has consciously avoided
  (see ``craftink-llm-provider-multi-model.md``: 一模态一配置, minimal
  dep tree). The hybrid retriever already depends on FlagEmbedding for
  bge-m3 / bge-reranker — adding LlamaIndex would add ~1.5 GB of
  transitive deps for one evaluation helper.
- The metric math is ~30 lines: hit_rate@k is the fraction of queries
  whose top-k contains at least one expected chunk; MRR is the mean
  reciprocal rank of the first hit; recall@k is the fraction of
  expected chunks present in the top-k.

API-shape compatibility with LlamaIndex
--------------------------------------
LlamaIndex's ``RetrieverEvaluator`` consumes a list of
``(query, expected_doc_ids)`` tuples via ``generate_question_context_pairs``.
Our ``EvalExample`` carries the same fields, and ``evaluate`` walks the
list the same way — so the migration path is a one-liner: swap the
implementation behind the same ``EvalExample`` / ``EvalReport`` types.
We document this in the module docstring so the trade-off is visible
to whoever reads this next.

Why ``EvalExample`` carries an explicit ``scope``
-------------------------------------------------
A real evaluation needs to fix the scope per example (some queries
target ``material_ids=[A]``, others test whole-corpus recall). The
default ``None`` means "no scope filter" — the retriever's own
``to_material_id_list()`` distinguishes ``None`` (whole corpus) from
``()`` (zero-row short-circuit), which is the correct semantic for an
eval set that wants to test "did the retriever pick the right chunk
*anywhere*?".

Edge cases (R1-R10 here, not just C4)
-------------------------------------
- Empty ``examples`` → empty report, ``n=0``, all metrics 0.0; the
  caller (CLI script / CI gate) is responsible for refusing to gate on
  a zero-size eval set.
- ``expected_chunk_ids`` empty for an example → the example is treated
  as "no ground truth" — it does NOT count toward the hit_rate
  denominator (a query with no expectation has no right answer to hit).
  This matches the standard IR eval convention.
- Top-k shorter than the expected chunk count → hit is counted only if
  the chunk appears within the available top-k. ``recall_at_k`` is
  capped at 1.0 per example (you can't recall 100 % of 5 expected
  chunks if you only returned 3).
"""
from __future__ import annotations

import dataclasses
import logging
import uuid
from typing import Awaitable, Callable, Iterable, Protocol

from app.adapters.retrieval.scope_filter import ScopeFilter
from app.application.ports.material_repository import RetrievedChunk

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Threshold gate (selection doc §6.11)
# ---------------------------------------------------------------------------

# The project's hard recall@10 floor for the hybrid retriever. Below
# this value the pipeline degrades the user experience too visibly
# (drafts lose citations, audit answers miss facts). C8 tuning bumps
# the achieved value; this constant is the *floor* the retriever must
# clear on every release.
DEFAULT_RECALL_K_THRESHOLD = 0.80


# ---------------------------------------------------------------------------
# Eval example
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class EvalExample:
    """One (query, expected_chunks) pair in the eval set.

    ``expected_chunk_ids`` is a set, not a list — order is irrelevant
    for hit_rate / recall@k, and sets give O(1) ``in`` for the hot loop.

    ``scope`` is the ScopeFilter to apply when retrieving for this
    query. ``None`` means "no scope filter" — i.e. whole-corpus search
    (matches the semantics of ``ScopeFilter(material_ids=None)``).
    """

    query: str
    expected_chunk_ids: frozenset[uuid.UUID]
    scope: ScopeFilter | None = None

    @classmethod
    def from_iterable(
        cls,
        query: str,
        expected_chunk_ids: Iterable[uuid.UUID],
        scope: ScopeFilter | None = None,
    ) -> "EvalExample":
        """Convenience constructor — accept any iterable (the JSON loader
        hands back a list of UUID strings)."""
        return cls(
            query=query,
            expected_chunk_ids=frozenset(expected_chunk_ids),
            scope=scope,
        )


# ---------------------------------------------------------------------------
# Retriever shape — narrow Protocol so tests inject a fake without pulling
# the production HybridRetriever (and FlagEmbedding) into the unit suite.
# ---------------------------------------------------------------------------


class RetrieverLike(Protocol):
    """Subset of HybridRetriever the evaluator calls.

    The evaluator needs ``recall_and_fuse`` (returns RRF-fused candidates)
    plus optional ``rerank`` (returns reranked top-k). The
    ``rerank=None`` branch lets the eval pass a bare-fused ranking
    through, which is how we measure the gain (or loss) from reranking.
    """

    async def recall_and_fuse(
        self,
        queries: list[str],
        scope: ScopeFilter,
        pool_top_n: int = 50,
    ) -> list[RetrievedChunk]: ...

    async def rerank(
        self,
        query: str,
        candidates: list[RetrievedChunk],
        top_k: int = 10,
    ) -> list[RetrievedChunk]: ...


# Re-typed alias so the function signature reads naturally.
Retriever = RetrieverLike


# ---------------------------------------------------------------------------
# Eval report
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class EvalReport:
    """Aggregated metrics over the eval set.

    Fields are the standard IR trio:

    - ``hit_rate_at_k`` — fraction of examples whose top-k contains at
      least one expected chunk.
    - ``recall_at_k`` — mean of (|expected ∩ top-k| / |expected|) across
      examples (only counting examples with non-empty expectations —
      the "no right answer" examples don't penalise recall).
    - ``mrr`` — mean reciprocal rank of the first hit; an example with
      no hit contributes 0.0.

    ``n`` is the number of examples actually evaluated (excluding
    no-ground-truth ones from hit_rate / mrr denominators; we count
    them in ``n_total`` for transparency).
    """

    n: int  # examples that contributed to hit_rate / mrr
    n_total: int  # examples passed in (including no-ground-truth)
    k: int
    hit_rate_at_k: float
    recall_at_k: float
    mrr: float
    used_rerank: bool

    def meets_threshold(
        self,
        *,
        recall_threshold: float = DEFAULT_RECALL_K_THRESHOLD,
    ) -> bool:
        """True iff ``recall_at_k ≥ recall_threshold``. C8/CI gate."""
        return self.recall_at_k >= recall_threshold

    def summary(self) -> str:
        """One-line human-readable summary for CLI / log output."""
        rerank_tag = "rerank=on" if self.used_rerank else "rerank=off"
        return (
            f"n={self.n}/{self.n_total} k={self.k} "
            f"hit_rate@{self.k}={self.hit_rate_at_k:.3f} "
            f"recall@{self.k}={self.recall_at_k:.3f} "
            f"mrr={self.mrr:.3f} {rerank_tag}"
        )


# ---------------------------------------------------------------------------
# Per-example metric helpers (private — pure functions over the top-k set)
# ---------------------------------------------------------------------------


def _hit_rank(top_k_ids: list[uuid.UUID], expected: set[uuid.UUID]) -> int | None:
    """Return the 0-based rank of the first expected id appearing in
    ``top_k_ids``, or ``None`` if no expected id is in the top-k.

    Stable: ties (same id) resolve to the first occurrence.
    """
    for i, cid in enumerate(top_k_ids):
        if cid in expected:
            return i
    return None


def _hit(rank: int | None) -> bool:
    return rank is not None


def _reciprocal_rank(rank: int | None) -> float:
    """Reciprocal rank: 1 / (rank + 1). 0.0 when no hit."""
    return 0.0 if rank is None else 1.0 / (rank + 1)


def _overlap_count(
    top_k_ids: list[uuid.UUID],
    expected: set[uuid.UUID],
) -> int:
    """Number of expected ids present in the top-k (capped at top-k size)."""
    if not expected or not top_k_ids:
        return 0
    return sum(1 for cid in top_k_ids if cid in expected)


# ---------------------------------------------------------------------------
# Main evaluate() entry point
# ---------------------------------------------------------------------------


# Signature: retriever returns the *top-k* ranking for one query. We
# use a Callable (not a Protocol method) because the production path
# needs to do an extra `await rerank(...)` that the bare-fused path
# skips — encoding the branching in a callable keeps evaluate() test-
# friendly (fakes can hand back whatever the test scenario needs).
RetrieverFn = Callable[
    [str, ScopeFilter | None, int],
    Awaitable[list[RetrievedChunk]],
]


async def _default_retriever_fn(
    retriever: Retriever,
    *,
    use_rerank: bool,
    top_k: int,
) -> RetrieverFn:
    """Closure that returns the right retriever fn for ``use_rerank``."""

    async def _fn(
        query: str,
        scope: ScopeFilter | None,
        k: int,
    ) -> list[RetrievedChunk]:
        s = scope or ScopeFilter()
        pool_size = max(top_k * 5, 50)  # ensure rerank has headroom
        candidates = await retriever.recall_and_fuse(
            [query], s, pool_top_n=pool_size,
        )
        if use_rerank:
            return await retriever.rerank(query, candidates, top_k=k)
        return candidates[:k]

    return _fn


async def evaluate(
    retriever: Retriever,
    examples: list[EvalExample],
    *,
    top_k: int = 10,
    use_rerank: bool = True,
) -> EvalReport:
    """Compute hit_rate@k / recall@k / MRR over ``examples``.

    Args:
        retriever: anything implementing the ``Retriever`` Protocol.
        examples: the eval set. Examples with empty
            ``expected_chunk_ids`` are skipped from the metric denominators
            (they have no right answer to hit) but counted in
            ``n_total``.
        top_k: the cutoff for hit / recall computation. Must be > 0.
        use_rerank: when True, call ``retriever.rerank`` after
            ``recall_and_fuse``. When False, use the bare RRF-fused
            ranking (useful for A/B testing the reranker's contribution).

    Returns:
        ``EvalReport`` with all metrics + the threshold gate.
    """
    if top_k <= 0:
        raise ValueError(f"top_k must be > 0; got {top_k}")

    if not examples:
        logger.warning("evaluate: empty eval set; metrics will all be 0.0")
        return EvalReport(
            n=0, n_total=0, k=top_k,
            hit_rate_at_k=0.0, recall_at_k=0.0, mrr=0.0,
            used_rerank=use_rerank,
        )

    retriever_fn = await _default_retriever_fn(
        retriever, use_rerank=use_rerank, top_k=top_k,
    )

    n = 0  # examples that contributed to the metric denominators
    hit_count = 0
    recall_sum = 0.0
    rr_sum = 0.0

    for example in examples:
        expected = set(example.expected_chunk_ids)
        # Empty expectation = no right answer → skip from the metric
        # denominators (matches standard IR eval convention; an empty
        # ground truth would otherwise inflate the recall denominator
        # and produce misleading 0.0 scores).
        if not expected:
            continue
        n += 1

        top_k_chunks = await retriever_fn(example.query, example.scope, top_k)
        top_k_ids = [c.chunk_id for c in top_k_chunks]

        rank = _hit_rank(top_k_ids, expected)
        if _hit(rank):
            hit_count += 1
        rr_sum += _reciprocal_rank(rank)

        overlap = _overlap_count(top_k_ids, expected)
        # Cap at top_k (you can't recall more than top_k even if
        # expected_count is larger).
        overlap = min(overlap, top_k)
        # Per-example recall@k = overlap / |expected|. The denominator
        # is the EXPECTED count (right-answer pool), not top_k.
        recall_sum += overlap / len(expected)

    hit_rate = hit_count / n if n else 0.0
    recall = recall_sum / n if n else 0.0
    mrr = rr_sum / n if n else 0.0

    report = EvalReport(
        n=n,
        n_total=len(examples),
        k=top_k,
        hit_rate_at_k=hit_rate,
        recall_at_k=recall,
        mrr=mrr,
        used_rerank=use_rerank,
    )
    logger.info("eval: %s", report.summary())
    return report


__all__ = [
    "EvalExample",
    "EvalReport",
    "Retriever",
    "evaluate",
    "DEFAULT_RECALL_K_THRESHOLD",
]
