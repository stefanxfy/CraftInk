"""Unit tests for ``BM25Retriever`` (Phase C / C2).

Covers the R1 (all-stopwords → empty), R2 (strict scope, None vs []
distinction), ``has_excluded_in_scope`` warning, ``top_n`` boundary,
and the ``tokenise_for_bm25`` + ``search_bm25`` integration path. We
mock ``MaterialRepository.search_bm25`` directly (the seam the
retriever actually depends on) — no DB needed.
"""
from __future__ import annotations

import logging
import uuid
from unittest.mock import AsyncMock, call

import pytest

from app.adapters.retrieval.bm25_retriever import BM25Retriever
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.application.ports.material_repository import RetrievedChunk


# -------- helpers --------


def _chunk(material_id: uuid.UUID | None = None, ordinal: int = 0) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        material_id=material_id or uuid.uuid4(),
        ordinal=ordinal,
        content_md="正文片段",
        distance=0.1,
    )


def _repo_returning(*chunks: RetrievedChunk) -> AsyncMock:
    """Build a fake repo whose ``search_bm25`` returns the given chunks."""
    repo = AsyncMock()
    repo.search_bm25 = AsyncMock(return_value=list(chunks))
    return repo


# -------- R1: all-stopwords query --------


async def test_recall_returns_empty_when_query_all_stopwords(caplog):
    """R1: query made entirely of stopwords (or df<2) → tokenise
    returns [] → retriever returns [] without ever calling the repo.

    The R1 contract: a "useless" query short-circuits at the retriever
    boundary so the hybrid caller can fall back to dense alone.
    """
    repo = _repo_returning()
    retriever = BM25Retriever(repo)

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.bm25_retriever"):
        out = await retriever.recall(
            "的了和是在",  # all stopwords (哈工大 + 百度 merged list)
            ScopeFilter(material_ids=(uuid.uuid4(),)),
        )

    assert out == []
    repo.search_bm25.assert_not_called()
    # The R1 warning is the signal ops uses to spot "useless" queries.
    assert any("tokenised to empty" in r.message for r in caplog.records)


async def test_recall_does_not_short_circuit_on_punctuation_only_query():
    """R1 boundary: only tokenise-returns-[] triggers the short-circuit.
    Punctuation tokens (``!``, ``?``, etc.) are NOT in the 1642-word
    stop-word table (see ``bm25_tokeniser._load_stopwords``), so jieba
    emits them as surviving tokens. The retriever hands them to the
    repo, whose own ``df < 2`` filter then returns no rows.

    Net effect: the *user-visible* result is the same empty list, but
    via the df<2 path, NOT the R1 short-circuit. This test pins that
    distinction so a future "let's also R1 on punctuation" tweak
    shows up as an explicit change rather than a silent behaviour
    shift.
    """
    repo = _repo_returning()  # df<2 naturally returns nothing
    retriever = BM25Retriever(repo)

    out = await retriever.recall(
        "   ! ? 。 ，  ",
        ScopeFilter(material_ids=(uuid.uuid4(),)),
    )

    assert out == []
    # R1 did NOT fire — the repo was called.
    repo.search_bm25.assert_awaited_once()
    _args, kwargs = repo.search_bm25.call_args
    tokens_passed = _args[0]
    # jieba.lcut_for_search keeps the punctuation token(s).
    assert any("!" in t or "?" in t for t in tokens_passed)


# -------- R2: strict scope (None vs []) --------


async def test_recall_passes_none_material_ids_to_repo():
    """R2: scope.material_ids=None (strict-empty / unspecified) → repo
    receives ``None`` and does its own whole-corpus-or-empty dispatch.

    We do NOT rewrite ``None`` to ``[]`` here — that would silently
    turn "scope unspecified" into "scope is empty list", violating
    the strict-scope contract documented in ``ScopeFilter``.
    """
    repo = _repo_returning(_chunk())
    retriever = BM25Retriever(repo)

    out = await retriever.recall(
        "python 装饰器 用法",
        ScopeFilter(material_ids=None),
    )

    assert len(out) == 1
    repo.search_bm25.assert_awaited_once()
    _args, kwargs = repo.search_bm25.call_args
    assert kwargs["material_ids"] is None  # preserved, not coerced to []


async def test_recall_passes_empty_list_to_repo():
    """R2: scope.material_ids=() (caller-explicit empty) → repo
    receives ``[]`` so its SQL ``WHERE material_id = ANY(...)`` of an
    empty list returns zero rows — also a fast no-op, but the
    ``None``-vs-``[]`` distinction is preserved for the repo to
    log / dispatch on."""
    repo = _repo_returning()  # no chunks; empty result expected
    retriever = BM25Retriever(repo)

    out = await retriever.recall(
        "python 装饰器 用法",
        ScopeFilter(material_ids=()),
    )

    assert out == []
    repo.search_bm25.assert_awaited_once()
    _args, kwargs = repo.search_bm25.call_args
    assert kwargs["material_ids"] == []  # preserved as []


async def test_recall_passes_material_ids_list_to_repo():
    """Non-empty scope: list of UUIDs reaches the repo unchanged in
    length and order (the retriever doesn't reorder — the repo's
    ORDER BY score DESC is authoritative for ranking)."""
    m1, m2 = uuid.uuid4(), uuid.uuid4()
    repo = _repo_returning(_chunk(material_id=m1), _chunk(material_id=m2))
    retriever = BM25Retriever(repo)

    out = await retriever.recall(
        "python 装饰器",
        ScopeFilter(material_ids=(m1, m2)),
    )

    assert len(out) == 2
    _args, kwargs = repo.search_bm25.call_args
    assert kwargs["material_ids"] == [m1, m2]
    # output order matches what the repo returned (rank order).
    assert out[0].material_id == m1
    assert out[1].material_id == m2


# -------- exclude-in-include warning --------


async def test_recall_warns_on_exclude_in_scope_overlap(caplog):
    """R2 helper: scope with exclude ∩ include overlap → log a
    warning so ops sees it, but the retriever still proceeds and
    returns whatever the repo gives back. The retriever is not the
    authority on "should this scope be empty"; it just surfaces the
    inconsistency."""
    m1, m2 = uuid.uuid4(), uuid.uuid4()
    repo = _repo_returning(_chunk(material_id=m1))
    retriever = BM25Retriever(repo)

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.bm25_retriever"):
        out = await retriever.recall(
            "python",
            ScopeFilter(material_ids=(m1, m2), exclude_material_ids=(m1,)),
        )

    # retriever still called the repo and returned the repo's answer.
    assert len(out) == 1
    repo.search_bm25.assert_awaited_once()
    assert any("exclude-in-include" in r.message for r in caplog.records)


# -------- top_n boundary --------


@pytest.mark.parametrize("top_n", [0, 1, 50, 1000])
async def test_recall_passes_top_n_to_repo(top_n):
    """``top_n`` is forwarded to the repo's ``limit`` parameter
    unchanged — the retriever does no re-truncation (the repo's
    LIMIT clause is authoritative for performance reasons)."""
    repo = _repo_returning()
    retriever = BM25Retriever(repo)

    await retriever.recall("python", ScopeFilter(material_ids=(uuid.uuid4(),)), top_n=top_n)

    _args, kwargs = repo.search_bm25.call_args
    assert kwargs["limit"] == top_n


# -------- repo error propagation --------


async def test_recall_propagates_repo_errors():
    """If the repo raises (e.g. DB connection drop), the retriever
    does NOT swallow it. C4 HybridRetriever is the layer that owns
    the R5/R6 "任一路失败不阻断" policy — keeping the per-path
    retriever strict makes C4's behaviour easy to reason about."""
    repo = AsyncMock()
    repo.search_bm25 = AsyncMock(side_effect=RuntimeError("DB down"))
    retriever = BM25Retriever(repo)

    with pytest.raises(RuntimeError, match="DB down"):
        await retriever.recall("python", ScopeFilter(material_ids=(uuid.uuid4(),)))


# -------- tokenise integration --------


async def test_recall_passes_tokenised_tokens_to_repo():
    """The retriever tokenises the query and hands the result to the
    repo as the first positional arg. We assert at least one real
    word survives (not all stopwords) so the R1 short-circuit above
    does NOT fire — i.e. the test actually exercises the repo path."""
    repo = _repo_returning(_chunk())
    retriever = BM25Retriever(repo)

    # "python 装饰器" — "python" survives (not in stopwords), "装饰器"
    # also survives (jieba segments it; not a function word).
    out = await retriever.recall(
        "python 装饰器",
        ScopeFilter(material_ids=(uuid.uuid4(),)),
    )

    assert len(out) == 1
    args, _kwargs = repo.search_bm25.call_args
    tokens_passed = args[0]
    assert isinstance(tokens_passed, list)
    assert len(tokens_passed) > 0
    # The tokens are the result of tokenise_for_bm25 — assert at least
    # one of the non-stopword terms survived (jieba is deterministic
    # enough to assert "python" or "装饰器" is in there).
    assert any("python" in t or "装饰" in t for t in tokens_passed)


# -------- concurrency (跨状态) --------


async def test_recall_is_safe_under_concurrent_calls():
    """The retriever holds no per-call state — the same instance can
    serve concurrent ``recall`` calls (e.g. multiple actors in a
    LangGraph run, R7 defence per the Phase A/B self-audit)."""
    repo = AsyncMock()
    repo.search_bm25 = AsyncMock(side_effect=lambda tokens, **kw: [_chunk()])
    retriever = BM25Retriever(repo)

    import asyncio

    results = await asyncio.gather(
        *[
            retriever.recall("python", ScopeFilter(material_ids=(uuid.uuid4(),)))
            for _ in range(10)
        ]
    )

    assert len(results) == 10
    assert all(len(r) == 1 for r in results)
    assert repo.search_bm25.await_count == 10
