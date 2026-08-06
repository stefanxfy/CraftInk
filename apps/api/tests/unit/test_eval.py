"""Unit tests for the Phase C / C7 retrieval evaluator.

Covers:

- ``EvalExample`` constructors (string + iterable of UUIDs).
- ``_hit_rank`` / ``_hit`` / ``_reciprocal_rank`` / ``_overlap_count``
  — the per-example metric helpers. These are pure functions over a
  top-k id list and a set of expected ids; no asyncio required.
- ``evaluate()`` end-to-end with a ``FakeRetriever`` — hit_rate@k,
  recall@k, MRR, plus the edge cases (empty examples, no-ground-truth
  examples, ties, partial hits).
- ``EvalReport.meets_threshold`` — the gate logic.
- The ``Retriever`` Protocol seam — fakes implementing only the
  surface the evaluator calls work without extra inheritance.

We do NOT test ``scripts/eval_hybrid_retrieval.py`` here; that needs a
live PG + FlagEmbedding + an authored JSON file (CI concern, not
unit-level).
"""
from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.adapters.retrieval.eval import (
    DEFAULT_RECALL_K_THRESHOLD,
    EvalExample,
    EvalReport,
    evaluate,
)
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.application.ports.material_repository import RetrievedChunk


# -------- helpers --------


def _chunk(chunk_id: uuid.UUID) -> RetrievedChunk:
    """Minimal chunk for the FakeRetriever; only ``chunk_id`` is read by
    the evaluator (chunk_id is the only field touched)."""
    return RetrievedChunk(
        chunk_id=chunk_id,
        material_id=uuid.uuid4(),
        ordinal=0,
        content_md="",
    )


class FakeRetriever:
    """Scriptable retriever for evaluate() tests.

    Each ``(query, scope)`` pair maps to a list of chunk_ids the retriever
    returns, in rank order. ``use_rerank=True`` (default in evaluate)
    triggers the rerank branch — here we just echo the recall_and_fuse
    output, since the FakeRetriever doesn't have a separate rerank.
    """

    def __init__(
        self,
        *,
        per_query: dict[str, list[uuid.UUID]] | None = None,
        default_ranking: list[uuid.UUID] | None = None,
    ) -> None:
        self._per_query = per_query or {}
        self._default = default_ranking or []
        self.calls: list[tuple[str, ScopeFilter]] = []

    async def recall_and_fuse(
        self,
        queries: list[str],
        scope: ScopeFilter,
        pool_top_n: int = 50,  # noqa: ARG002 — not used by the fake
    ) -> list[RetrievedChunk]:
        for q in queries:
            self.calls.append((q, scope))
        ids = self._per_query.get(queries[0], self._default)
        return [_chunk(i) for i in ids]

    async def rerank(
        self,
        query: str,  # noqa: ARG002
        candidates: list[RetrievedChunk],
        top_k: int = 10,
    ) -> list[RetrievedChunk]:
        return candidates[:top_k]


# -------- EvalExample --------


def test_eval_example_from_iterable_accepts_list_of_uuids():
    ids = [uuid.uuid4(), uuid.uuid4()]
    ex = EvalExample.from_iterable("q", ids)
    assert ex.query == "q"
    assert ex.expected_chunk_ids == frozenset(ids)
    assert ex.scope is None


def test_eval_example_from_iterable_accepts_iterable_not_list():
    """Iterables (e.g. generators, sets) should work — frozenset() needs
    to consume them."""
    ids = {uuid.uuid4(), uuid.uuid4(), uuid.uuid4()}
    ex = EvalExample.from_iterable("q", ids)
    assert len(ex.expected_chunk_ids) == 3


def test_eval_example_scope_default_none_means_whole_corpus():
    """Default scope is None — the evaluator treats this as "no scope
    filter" (the retriever's ScopeFilter() default), which is whole-
    corpus. A bare ScopeFilter(material_ids=None) means the same thing."""
    ex = EvalExample.from_iterable("q", [uuid.uuid4()])
    assert ex.scope is None


def test_eval_example_with_explicit_empty_scope_is_distinct_from_none():
    """An empty ScopeFilter() and None are NOT the same — the empty one
    is still a valid (but always-empty) scope. EvalExample carries
    them as distinct values; the caller decides."""
    ex = EvalExample.from_iterable("q", [uuid.uuid4()], scope=ScopeFilter())
    assert ex.scope == ScopeFilter()
    assert ex.scope is not None


# -------- _hit_rank / _hit / _reciprocal_rank / _overlap_count --------


def test_hit_rank_first_occurrence_wins():
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    # b appears at index 1; that's the first hit.
    assert _hit_rank([a, b, c], {b}) == 1
    assert _hit_rank([a, b, c], {c, b}) == 1  # first by rank


def test_hit_rank_returns_none_when_no_hit():
    a, b = uuid.uuid4(), uuid.uuid4()
    assert _hit_rank([a], {b}) is None


def test_hit_rank_empty_top_k_returns_none():
    assert _hit_rank([], {uuid.uuid4()}) is None


def test_hit_rank_empty_expected_returns_none():
    """No expected → no right answer → no hit (regardless of top-k)."""
    assert _hit_rank([uuid.uuid4(), uuid.uuid4()], set()) is None


def test_hit_helper():
    assert _hit(0) is True
    assert _hit(5) is True
    assert _hit(None) is False


def test_reciprocal_rank():
    """RR(rank) = 1 / (rank + 1). rank==None → 0.0."""
    assert _reciprocal_rank(0) == 1.0
    assert _reciprocal_rank(1) == 0.5
    assert _reciprocal_rank(9) == pytest.approx(1 / 10)
    assert _reciprocal_rank(None) == 0.0


def test_overlap_count_counts_unique_expected_in_top_k():
    a, b, c, d = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    # top_k=[a, b, c, d], expected={a, c, e} → overlap=2 (a, c).
    assert _overlap_count([a, b, c, d], {a, c, uuid.uuid4()}) == 2


def test_overlap_count_empty_inputs_return_zero():
    assert _overlap_count([], {uuid.uuid4()}) == 0
    assert _overlap_count([uuid.uuid4()], set()) == 0
    assert _overlap_count([], set()) == 0


# These helpers are imported privately below; re-expose them via the
# public module path for tests that want to exercise them in isolation.


def _hit_rank(top_k_ids, expected):
    from app.adapters.retrieval.eval import _hit_rank as _impl

    return _impl(top_k_ids, expected)


def _hit(rank):
    from app.adapters.retrieval.eval import _hit as _impl

    return _impl(rank)


def _reciprocal_rank(rank):
    from app.adapters.retrieval.eval import _reciprocal_rank as _impl

    return _impl(rank)


def _overlap_count(top_k_ids, expected):
    from app.adapters.retrieval.eval import _overlap_count as _impl

    return _impl(top_k_ids, expected)


# -------- evaluate() end-to-end --------


async def test_evaluate_all_hits_yields_hit_rate_1_and_mrr_1():
    """3 examples, each with a perfect hit at rank 0 → hit_rate=1.0,
    MRR=1.0, recall_at_k=1.0."""
    q1, q2, q3 = "a", "b", "c"
    e1, e2, e3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    other = uuid.uuid4()
    retriever = FakeRetriever(
        per_query={
            # Each query's expected id is the FIRST element of its ranking
            # → first hit at rank 0 → RR=1.0.
            q1: [e1, other, other, other],
            q2: [e2, other, other, other],
            q3: [e3, other, other, other],
        },
    )
    examples = [
        EvalExample.from_iterable(q1, [e1]),
        EvalExample.from_iterable(q2, [e2]),
        EvalExample.from_iterable(q3, [e3]),
    ]
    report = await evaluate(retriever, examples, top_k=4)

    assert report.n == 3
    assert report.n_total == 3
    assert report.k == 4
    assert report.hit_rate_at_k == 1.0
    assert report.recall_at_k == 1.0
    assert report.mrr == 1.0
    assert report.used_rerank is True


async def test_evaluate_all_misses_yields_zero_metrics():
    """3 examples, none of the expected ids appear in the top-k → all
    metrics 0.0."""
    q1, q2, q3 = "a", "b", "c"
    e1, e2, e3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    retriever = FakeRetriever(
        default_ranking=[uuid.uuid4(), uuid.uuid4(), uuid.uuid4()],
    )
    examples = [
        EvalExample.from_iterable(q1, [e1]),
        EvalExample.from_iterable(q2, [e2]),
        EvalExample.from_iterable(q3, [e3]),
    ]
    report = await evaluate(retriever, examples, top_k=3)

    assert report.n == 3
    assert report.hit_rate_at_k == 0.0
    assert report.recall_at_k == 0.0
    assert report.mrr == 0.0


async def test_evaluate_partial_recall_per_example():
    """Example expects 4 chunks, top-k contains 2 → per-example recall = 0.5.
    Average across 2 such examples = 0.5."""
    expected_a = {uuid.uuid4() for _ in range(4)}
    expected_b = {uuid.uuid4() for _ in range(4)}
    # Each query's ranking puts 2 of its own expected ids at ranks 0–1,
    # then 2 padding chunks. So per-example recall = 2/4 = 0.5.
    hits_a = list(expected_a)[:2]
    hits_b = list(expected_b)[:2]
    padding = [uuid.uuid4() for _ in range(2)]
    retriever = FakeRetriever(
        per_query={
            "a": hits_a + padding,
            "b": hits_b + padding,
        },
    )
    examples = [
        EvalExample.from_iterable("a", expected_a),
        EvalExample.from_iterable("b", expected_b),
    ]
    report = await evaluate(retriever, examples, top_k=4)

    assert report.n == 2
    assert report.hit_rate_at_k == 1.0  # both had at least 1 hit
    assert report.recall_at_k == pytest.approx(0.5)  # 0.5 + 0.5 / 2
    assert report.mrr == 1.0  # first hit at rank 0 for both


async def test_evaluate_mrr_reflects_first_hit_position():
    """Example A: hit at rank 0 → RR=1.0; Example B: hit at rank 4 → RR=0.2.
    Average MRR = 0.6."""
    e1, e2 = uuid.uuid4(), uuid.uuid4()
    padding = [uuid.uuid4() for _ in range(5)]
    retriever = FakeRetriever(
        per_query={
            "a": [e1] + padding,
            "b": padding[:4] + [e2],
        },
    )
    examples = [
        EvalExample.from_iterable("a", [e1]),
        EvalExample.from_iterable("b", [e2]),
    ]
    report = await evaluate(retriever, examples, top_k=10)

    assert report.mrr == pytest.approx((1.0 + 0.2) / 2)


async def test_evaluate_top_k_truncates_ranking():
    """Top-k=2 but the candidate has the expected chunk at rank 5 →
    no hit. Demonstrates the eval correctly truncates the ranking."""
    expected = uuid.uuid4()
    padding = [uuid.uuid4() for _ in range(5)]
    ranking = padding + [expected] + padding  # expected at rank 5
    retriever = FakeRetriever(default_ranking=ranking)

    examples = [EvalExample.from_iterable("q", [expected])]
    report = await evaluate(retriever, examples, top_k=2)

    assert report.hit_rate_at_k == 0.0
    assert report.recall_at_k == 0.0
    assert report.mrr == 0.0


async def test_evaluate_no_ground_truth_examples_skipped_from_denominators():
    """An example with empty expected_chunk_ids has no right answer; it
    must be skipped from the metric denominators but counted in n_total."""
    real_expected = uuid.uuid4()
    retriever = FakeRetriever(default_ranking=[real_expected])

    examples = [
        EvalExample.from_iterable("real", [real_expected]),
        # No ground truth — counts in n_total, NOT in n.
        EvalExample.from_iterable("nothing", []),
        EvalExample.from_iterable("also_nothing", set()),
    ]
    report = await evaluate(retriever, examples, top_k=2)

    assert report.n == 1  # only the real one counts
    assert report.n_total == 3  # all three were passed in
    assert report.hit_rate_at_k == 1.0  # 1/1
    assert report.recall_at_k == 1.0
    assert report.mrr == 1.0


async def test_evaluate_empty_examples_returns_zero_report():
    """No examples → n=0, n_total=0, all metrics 0.0 (no division by zero)."""
    retriever = FakeRetriever()
    report = await evaluate(retriever, [], top_k=10)

    assert report.n == 0
    assert report.n_total == 0
    assert report.hit_rate_at_k == 0.0
    assert report.recall_at_k == 0.0
    assert report.mrr == 0.0


async def test_evaluate_top_k_must_be_positive():
    retriever = FakeRetriever()
    with pytest.raises(ValueError, match="top_k must be > 0"):
        await evaluate(retriever, [], top_k=0)
    with pytest.raises(ValueError, match="top_k must be > 0"):
        await evaluate(retriever, [], top_k=-1)


async def test_evaluate_no_rerank_branch_skips_rerank_call():
    """use_rerank=False: only recall_and_fuse is invoked; the FakeRetriever
    records exactly one call per example regardless. The report's
    ``used_rerank`` flag flips to False."""
    expected = uuid.uuid4()
    retriever = FakeRetriever(default_ranking=[expected])
    examples = [EvalExample.from_iterable("q", [expected])]

    report = await evaluate(retriever, examples, top_k=5, use_rerank=False)

    assert report.used_rerank is False
    assert report.hit_rate_at_k == 1.0
    # Two calls per example? recall_and_fuse + rerank. With use_rerank=False
    # only recall_and_fuse runs — exactly 1 call.
    assert len(retriever.calls) == 1


async def test_evaluate_scope_is_passed_through_to_retriever():
    """The per-example ScopeFilter must reach the retriever as-is. The
    fake records the scope; we assert on it."""
    expected = uuid.uuid4()
    mid = uuid.uuid4()
    scope = ScopeFilter(material_ids=[mid])
    retriever = FakeRetriever(default_ranking=[expected])
    examples = [
        EvalExample.from_iterable("q", [expected], scope=scope),
    ]

    await evaluate(retriever, examples, top_k=3)

    assert retriever.calls == [("q", scope)]


async def test_evaluate_none_scope_is_normalised_to_empty_filter():
    """Default scope (None) is handed to the retriever as ScopeFilter()
    (no material_ids) — i.e. whole-corpus. The fake records the
    normalised value."""
    expected = uuid.uuid4()
    retriever = FakeRetriever(default_ranking=[expected])
    examples = [EvalExample.from_iterable("q", [expected])]

    await evaluate(retriever, examples, top_k=2)

    (_, scope_passed), = retriever.calls
    assert scope_passed == ScopeFilter()


async def test_evaluate_recall_caps_overlap_at_top_k():
    """Per-example overlap is capped at top_k. If expected has 10 chunks
    and only 3 are returned in top_k=3, recall=0.3 (not 1.0)."""
    expected_set = {uuid.uuid4() for _ in range(10)}
    # Top-k=3 contains exactly 3 of the 10 expected.
    ranking = list(expected_set)[:3]
    retriever = FakeRetriever(default_ranking=ranking)

    examples = [EvalExample.from_iterable("q", expected_set)]
    report = await evaluate(retriever, examples, top_k=3)

    assert report.hit_rate_at_k == 1.0
    assert report.recall_at_k == pytest.approx(0.3)


# -------- EvalReport.meets_threshold --------


def test_eval_report_meets_threshold_default_recall_80_pct():
    report = EvalReport(
        n=10, n_total=10, k=10,
        hit_rate_at_k=0.9, recall_at_k=0.85, mrr=0.7,
        used_rerank=True,
    )
    assert report.meets_threshold() is True  # default 0.80


def test_eval_report_below_default_threshold_fails():
    report = EvalReport(
        n=10, n_total=10, k=10,
        hit_rate_at_k=0.6, recall_at_k=0.79, mrr=0.5,
        used_rerank=True,
    )
    assert report.meets_threshold() is False  # 0.79 < 0.80


def test_eval_report_custom_threshold_respected():
    report = EvalReport(
        n=10, n_total=10, k=10,
        hit_rate_at_k=0.9, recall_at_k=0.85, mrr=0.7,
        used_rerank=True,
    )
    assert report.meets_threshold(recall_threshold=0.90) is False
    assert report.meets_threshold(recall_threshold=0.80) is True


def test_eval_report_default_threshold_constant_matches_doc():
    """DEFAULT_RECALL_K_THRESHOLD must match the selection-doc §6.11
    floor (0.80). If a future tuning round lifts the floor, bump this
    constant AND update the selection doc."""
    assert DEFAULT_RECALL_K_THRESHOLD == 0.80


def test_eval_report_summary_is_human_readable():
    report = EvalReport(
        n=5, n_total=7, k=10,
        hit_rate_at_k=0.8, recall_at_k=0.75, mrr=0.6,
        used_rerank=True,
    )
    s = report.summary()
    assert "n=5/7" in s
    assert "k=10" in s
    assert "hit_rate@10=0.800" in s
    assert "recall@10=0.750" in s
    assert "mrr=0.600" in s
    assert "rerank=on" in s


def test_eval_report_summary_rerank_off_marker():
    report = EvalReport(
        n=1, n_total=1, k=5,
        hit_rate_at_k=0.0, recall_at_k=0.0, mrr=0.0,
        used_rerank=False,
    )
    assert "rerank=off" in report.summary()