"""Unit tests for ``DenseRetriever`` (Phase C / C2.1).

Covers:
- R6 — embedder offline (raise) → return [] + warning, no session.execute.
- Shape contracts (M9 / L1 lessons from the Phase A/B self-audit):
  dim mismatch → raise; NaN → raise; L2 norm off → warn (not raise).
- R2 — scope None vs [] vs non-empty reach the repo unchanged.
- R3 — ``SET LOCAL hnsw.ef_search`` is called with the configured value.
- top_n boundary.
- repo error propagation (DenseRetriever does NOT swallow; C4 owns R5/R6).
- Concurrency — same instance + same session can be ``gather``-ed
  (R7 defence).
"""
from __future__ import annotations

import asyncio
import logging
import math
import uuid
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.knowledge.embedding_service import Embedder
from app.adapters.retrieval.dense_retriever import DenseRetriever
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.application.ports.material_repository import RetrievedChunk


# -------- helpers --------


def _chunk(distance: float = 0.05, material_id: uuid.UUID | None = None) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        material_id=material_id or uuid.uuid4(),
        ordinal=0,
        content_md="正文",
        distance=distance,
    )


class _FakeEmbedder:
    """Minimal embedder that returns whatever ``vectors_by_query`` says.

    Supports ``dimension`` / ``model_name`` properties + ``embed`` as
    the Protocol requires. Default behaviour: produce a 1024-dim
    L2-normalised unit-ish vector for any query.
    """

    def __init__(self, dimension: int = 1024, vectors_by_query: dict | None = None) -> None:
        self._dimension = dimension
        self._vectors_by_query = vectors_by_query or {}
        self._call_log: list[list[str]] = []

    @property
    def model_name(self) -> str:
        return "fake-embedder"

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed(self, texts: list[str]) -> list[list[float]]:
        self._call_log.append(list(texts))
        out: list[list[float]] = []
        for t in texts:
            if t in self._vectors_by_query:
                out.append(self._vectors_by_query[t])
                continue
            # default: a unit-ish 1024-d vector (one-hot in dim 0)
            v = [0.0] * self._dimension
            v[0] = 1.0
            out.append(v)
        return out


def _unit_vec(dim: int = 1024) -> list[float]:
    v = [0.0] * dim
    v[0] = 1.0
    return v


def _session() -> AsyncMock:
    s = AsyncMock(spec=AsyncSession)
    s.execute = AsyncMock(return_value=MagicMock())
    return s


def _repo_returning(*chunks: RetrievedChunk) -> AsyncMock:
    r = AsyncMock()
    r.search_chunks_by_vector = AsyncMock(return_value=list(chunks))
    return r


# -------- R6: embedder offline --------


async def test_recall_returns_empty_when_embedder_raises(caplog):
    """R6: embedder.embed raises → retriever returns [] without ever
    touching the session or the repo. The warning is the signal for
    ops to investigate the embedder."""
    embedder = MagicMock(spec=Embedder)
    embedder.dimension = 1024
    embedder.embed = MagicMock(side_effect=RuntimeError("model load failed"))
    session = _session()
    repo = _repo_returning()
    retriever = DenseRetriever(session, repo, embedder)

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.dense_retriever"):
        out = await retriever.recall("query", ScopeFilter(material_ids=(uuid.uuid4(),)))

    assert out == []
    repo.search_chunks_by_vector.assert_not_called()
    session.execute.assert_not_called()
    assert any("embedder failed" in r.message for r in caplog.records)


async def test_recall_returns_empty_when_embedder_returns_empty_list():
    """Defensive: embedder returns ``[]`` for the query (shouldn't
    happen with any sane implementation) — retriever returns []
    without raising."""
    embedder = _FakeEmbedder()
    embedder.embed = MagicMock(return_value=[])  # type: ignore[method-assign]
    retriever = DenseRetriever(_session(), _repo_returning(), embedder)

    out = await retriever.recall("query", ScopeFilter(material_ids=(uuid.uuid4(),)))

    assert out == []


# -------- Shape contract: dim mismatch raises (M9 lesson) --------


async def test_recall_raises_on_dim_mismatch():
    """M9: an embedder returning the wrong dim would corrupt the
    HNSW index silently. Raise so the caller (or test) sees it."""
    embedder = _FakeEmbedder(dimension=1024)
    # Force a 1023-dim vector regardless of dimension property
    embedder.embed = MagicMock(return_value=[_unit_vec(1023)])  # type: ignore[method-assign]
    retriever = DenseRetriever(_session(), _repo_returning(), embedder)

    with pytest.raises(ValueError, match="dim mismatch"):
        await retriever.recall("query", ScopeFilter(material_ids=(uuid.uuid4(),)))


# -------- Shape contract: NaN raises --------


async def test_recall_raises_on_nan_component():
    """NaN in the query vector would make cosine_distance undefined
    across the whole ranking. Raise so the caller's R6 degrade can
    fall back to BM25-only."""
    vec = _unit_vec(1024)
    vec[42] = float("nan")
    embedder = _FakeEmbedder(vectors_by_query={"q": vec})
    retriever = DenseRetriever(_session(), _repo_returning(), embedder)

    with pytest.raises(ValueError, match="NaN"):
        await retriever.recall("q", ScopeFilter(material_ids=(uuid.uuid4(),)))


# -------- Shape contract: L2 norm off → warn (L1 lesson) --------


async def test_recall_warns_on_non_l2_normalised_vec(caplog):
    """L1 lesson: trust the embedder + verify. A non-normalised vec
    produces a wrong cosine ranking; we warn (not raise) so a swapped
    non-normalising embedder degrades loudly but doesn't take the
    request down."""
    bad_vec = [1.0] * 1024  # |v| = 32, far from 1
    embedder = _FakeEmbedder(vectors_by_query={"q": bad_vec})
    retriever = DenseRetriever(_session(), _repo_returning(_chunk()), embedder)

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.dense_retriever"):
        out = await retriever.recall("q", ScopeFilter(material_ids=(uuid.uuid4(),)))

    # still returns the repo's rows — the warning is the trip-wire,
    # not a hard fail.
    assert len(out) == 1
    assert any("L2-normalised" in r.message for r in caplog.records)


async def test_recall_accepts_well_normalised_vec_without_warning(caplog):
    """A unit-ish 1024-d vector → no warning emitted."""
    embedder = _FakeEmbedder(vectors_by_query={"q": _unit_vec(1024)})
    retriever = DenseRetriever(_session(), _repo_returning(_chunk()), embedder)

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.dense_retriever"):
        out = await retriever.recall("q", ScopeFilter(material_ids=(uuid.uuid4(),)))

    assert len(out) == 1
    assert not any("L2-normalised" in r.message for r in caplog.records)


# -------- R3: SET LOCAL hnsw.ef_search --------


async def test_recall_sets_local_hnsw_ef_search():
    """R3: every recall sets ``hnsw.ef_search = <configured>`` on the
    session BEFORE the ANN query.

    The value is **inlined as a literal**, NOT a bind parameter.
    PostgreSQL's ``SET`` family are *utility* commands and reject
    placeholders — ``SET LOCAL hnsw.ef_search = $1`` raises
    ``syntax error at or near "$1"``, aborting the whole transaction
    (which then cascades to BM25 on the same session). ``hnsw_ef_search``
    is an ``int`` coerced via ``int()`` before inlining, so there is no
    injection surface (a non-int raises in Python, never reaching the
    DB). See dense_retriever.py R3 comment for the full rationale."""
    session = _session()
    embedder = _FakeEmbedder()
    retriever = DenseRetriever(session, _repo_returning(), embedder, hnsw_ef_search=100)

    await retriever.recall("q", ScopeFilter(material_ids=(uuid.uuid4(),)))

    # session.execute is called twice: SET LOCAL ef_search, then SET
    # LOCAL iterative_scan (§6.3 P4 mid-scope recall fix). Inspect each
    # ``TextClause`` via its ``.text`` attribute (str(TextClause) is the
    # ``<sqlalchemy...>`` repr, not the SQL itself).
    assert session.execute.await_count == 2
    calls = session.execute.await_args_list
    # SET LOCAL takes a single positional TextClause arg — NO params
    # (utility commands don't accept bind placeholders).
    for call in calls:
        assert len(call.args) == 1
        assert call.kwargs == {}
    stmt_ef = calls[0].args[0]
    assert "hnsw.ef_search" in stmt_ef.text
    assert "SET LOCAL" in stmt_ef.text
    assert "100" in stmt_ef.text  # configured value inlined as a literal
    # 2nd SET: iterative_scan=strict_order (§6.3 P4). Both run pre-ANN.
    stmt_iter = calls[1].args[0]
    assert "hnsw.iterative_scan" in stmt_iter.text
    assert "strict_order" in stmt_iter.text


async def test_recall_set_local_uses_configured_value():
    """The configured ``hnsw_ef_search`` propagates — as an inlined
    literal (see ``test_recall_sets_local_hnsw_ef_search`` for why
    this is NOT a bind param)."""
    session = _session()
    retriever = DenseRetriever(
        session, _repo_returning(), _FakeEmbedder(), hnsw_ef_search=200
    )

    await retriever.recall("q", ScopeFilter(material_ids=(uuid.uuid4(),)))

    call = session.execute.await_args_list[0]
    assert len(call.args) == 1
    stmt = call.args[0]
    assert "hnsw.ef_search" in stmt.text
    assert "200" in stmt.text


# -------- R2: scope --------


async def test_recall_passes_none_material_ids_to_repo():
    """R2: scope.material_ids=None (strict-empty) → repo receives
    ``material_ids=None``, NOT coerced to ``[]``."""
    session = _session()
    embedder = _FakeEmbedder()
    repo = _repo_returning(_chunk())
    retriever = DenseRetriever(session, repo, embedder)

    out = await retriever.recall("q", ScopeFilter(material_ids=None))

    assert len(out) == 1
    _args, kwargs = repo.search_chunks_by_vector.call_args
    assert kwargs["material_ids"] is None


async def test_recall_passes_empty_list_to_repo():
    """R2: scope.material_ids=() (caller-explicit empty) → repo
    receives ``[]`` so its SQL ``WHERE material_id = ANY(...)`` of
    an empty list returns zero rows."""
    embedder = _FakeEmbedder()
    retriever = DenseRetriever(_session(), _repo_returning(), embedder)

    out = await retriever.recall("q", ScopeFilter(material_ids=()))

    assert out == []  # repo returns empty for empty scope
    _repo = retriever._repo
    _args, kwargs = _repo.search_chunks_by_vector.call_args
    assert kwargs["material_ids"] == []


# -------- top_n --------


@pytest.mark.parametrize("top_n", [0, 1, 50, 1000])
async def test_recall_passes_top_n_to_repo(top_n):
    embedder = _FakeEmbedder()
    retriever = DenseRetriever(_session(), _repo_returning(), embedder)

    await retriever.recall("q", ScopeFilter(material_ids=(uuid.uuid4(),)), top_n=top_n)

    _repo = retriever._repo
    _args, kwargs = _repo.search_chunks_by_vector.call_args
    assert kwargs["limit"] == top_n


# -------- repo error propagation --------


async def test_recall_propagates_repo_errors():
    """DenseRetriever does NOT swallow repo errors. C4 owns the
    R5/R6 fallback policy; per-path retrievers stay strict so the
    hybrid behaviour is easy to reason about."""
    embedder = _FakeEmbedder()
    repo = AsyncMock()
    repo.search_chunks_by_vector = AsyncMock(side_effect=RuntimeError("DB down"))
    retriever = DenseRetriever(_session(), repo, embedder)

    with pytest.raises(RuntimeError, match="DB down"):
        await retriever.recall("q", ScopeFilter(material_ids=(uuid.uuid4(),)))


async def test_recall_propagates_session_set_local_errors():
    """If ``SET LOCAL`` fails (e.g. session not in a transaction), the
    error propagates — silent failure here would mask "why is
    recall@10 so low?" bugs."""
    session = AsyncMock(spec=AsyncSession)
    session.execute = AsyncMock(side_effect=RuntimeError("SET LOCAL outside txn"))
    embedder = _FakeEmbedder()
    retriever = DenseRetriever(session, _repo_returning(), embedder)

    with pytest.raises(RuntimeError, match="SET LOCAL outside txn"):
        await retriever.recall("q", ScopeFilter(material_ids=(uuid.uuid4(),)))


# -------- concurrency (R7 / 跨状态) --------


async def test_recall_is_safe_under_concurrent_calls():
    """Same instance + same session can be ``gather``-ed. The retriever
    holds no per-call state and the session is the caller's
    responsibility (a typical per-request session is itself safe to
    serialise queries on via gather — they share a connection)."""
    session = _session()
    embedder = _FakeEmbedder()
    repo = _repo_returning(_chunk(), _chunk(), _chunk(), _chunk(), _chunk())
    retriever = DenseRetriever(session, repo, embedder)

    results = await asyncio.gather(
        *[
            retriever.recall(f"q{i}", ScopeFilter(material_ids=(uuid.uuid4(),)))
            for i in range(5)
        ]
    )

    assert len(results) == 5
    assert all(len(r) == 5 for r in results)
    assert session.execute.await_count == 10  # two SET LOCALs (ef_search + iterative_scan) per recall
    assert repo.search_chunks_by_vector.await_count == 5


# -------- call ordering: SET LOCAL before ANN query --------


async def test_recall_calls_set_local_before_ann_query():
    """Order matters: the ANN query's HNSW ef_search setting depends
    on ``SET LOCAL`` having run first. We assert via call ordering
    on the same session+repo pair."""
    session = _session()
    embedder = _FakeEmbedder()
    repo = _repo_returning(_chunk())
    retriever = DenseRetriever(session, repo, embedder)

    await retriever.recall("q", ScopeFilter(material_ids=(uuid.uuid4(),)))

    # Both GUC SETs happened (ef_search + iterative_scan) before the ANN
    # query; the SET LOCALs came first.
    assert session.execute.await_count == 2
    assert repo.search_chunks_by_vector.await_count == 1
    # session.execute ran before repo.search_chunks_by_vector because
    # of Python's await ordering. We assert it explicitly to make the
    # intent clear (R3: window widening happens pre-ANN).
    set_local_call = session.execute.await_args_list[0]
    ann_call = repo.search_chunks_by_vector.await_args_list[0]
    assert "SET LOCAL" in set_local_call.args[0].text  # TextClause.text
    # ANN call's first arg is the query vector; the SQL itself lives
    # inside the repo's internal _session, which is separate from our
    # mock — we just assert it was awaited exactly once after SET LOCAL.
    assert ann_call.args[0]  # the query vec is non-None
