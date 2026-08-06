"""Unit tests for the retrieval runner (Phase C / C5 — hybrid path).

After Phase C / C5 the runner: returns the no-op note when queries are
emitted + KB on but no hybrid_retriever is wired (full_inject path);
runs REAL hybrid retrieval + rerank via ``HybridRetriever`` when a
retriever is wired (full_inject=False path); runs REAL web searches via
``_run_web_search`` when ``web_enabled`` (mocked here) and appends a
``<web>`` block; stays empty on no queries / no session.

The previous ``_PLACEHOLDER_NOTE`` constant is replaced by
``_NO_RETRIEVER_NOTE`` (the semantic is now "no retriever configured"
— full_inject path), but the wording is identical for backward compat.
"""
from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest

from app.infrastructure.langgraph import tools as tools_mod
from app.infrastructure.langgraph.tools import (
    _NO_RETRIEVER_NOTE,
    _make_retrieval_runner,
)
from app.application.ports.material_repository import RetrievedChunk


# -------- helpers --------


def _chunk(
    *,
    chunk_id: uuid.UUID | None = None,
    material_id: uuid.UUID | None = None,
    ordinal: int = 0,
    content_md: str = "正文",
    rrf_score: float = 0.0,
    rerank_score: float | None = None,
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id or uuid.uuid4(),
        material_id=material_id or uuid.uuid4(),
        ordinal=ordinal,
        content_md=content_md,
        distance=0.05,
        rrf_score=rrf_score,
        rerank_score=rerank_score,
    )


def _fake_hybrid(
    *,
    recall_returns: list[RetrievedChunk] | None = None,
    rerank_returns: list[RetrievedChunk] | None = None,
    recall_raises: BaseException | None = None,
) -> AsyncMock:
    """Build a fake ``HybridRetriever`` whose ``recall_and_fuse`` /
    ``rerank`` return the configured lists.

    NB: per the HybridRetriever surface, BOTH ``recall_and_fuse`` AND
    ``rerank`` are ``async def`` (rerank is kept async for interface
    consistency even though the underlying BgeReranker.compute_scores is
    a sync torch forward). Mirror that with AsyncMock — a sync MagicMock
    here would mask a missing ``await`` in the caller (the F1 bug that
    shipped in tools.py precisely because this test asserted it as "sync").
    """
    from unittest.mock import MagicMock

    h = MagicMock()
    if recall_raises is not None:
        h.recall_and_fuse = AsyncMock(side_effect=recall_raises)
    else:
        h.recall_and_fuse = AsyncMock(return_value=list(recall_returns or []))
    h.rerank = AsyncMock(return_value=list(rerank_returns or []))
    return h


def _run(
    queries,
    *,
    use_kb=True,
    web=False,
    session=None,
    hybrid_retriever=None,
    selected_material_ids=None,
):
    runner = _make_retrieval_runner(
        selected_material_ids=selected_material_ids,
        hybrid_retriever=hybrid_retriever,
        use_kb=use_kb,
        web_enabled=web,
        session=session,
    )
    return asyncio.run(runner(queries))


# -------- backward-compat (legacy full_inject path) --------


def test_returns_no_retriever_note_when_kb_on_no_hybrid_retriever():
    """Legacy / C6 full_inject path: KB on, but no hybrid_retriever wired
    → return the no-op note (telling LLM corpus is already in first
    HumanMessage)."""
    out = _run(use_kb=True, web=False, queries=["LangGraph 用法", "reflection"])
    assert out == _NO_RETRIEVER_NOTE
    assert "全部素材已在首条消息" in out


def test_returns_empty_when_no_queries():
    assert _run(use_kb=True, web=False, queries=[]) == ""
    # whitespace-only queries count as empty too
    assert _run(use_kb=True, web=False, queries=["   "]) == ""


def test_web_disabled_never_searches():
    """web disabled → no web block, even with queries + session."""
    assert _run(use_kb=False, web=False, queries=["q"], session="SESSION") == ""
    # hybrid_retriever + use_kb=False → no KB block either
    hybrid = _fake_hybrid(
        recall_returns=[_chunk()],
        rerank_returns=[_chunk()],
    )
    assert _run(
        queries=["q"],
        use_kb=False,
        session="SESSION",
        hybrid_retriever=hybrid,
    ) == ""


def test_web_enabled_without_session_skips_search():
    """web enabled but session None → _run_web_search returns "" → no web block."""
    assert _run(use_kb=False, web=True, queries=["q"], session=None) == ""


def test_web_enabled_invokes_run_web_search(monkeypatch):
    """KB on (with no hybrid_retriever, legacy path) + web enabled →
    no-op note + web block."""
    calls = []

    async def fake(session, queries):
        calls.append((session, list(queries)))
        return "<web>FAKE</web>"

    monkeypatch.setattr(tools_mod, "_run_web_search", fake)
    out = _run(use_kb=True, web=True, queries=["q1", "q2"], session="S")
    assert _NO_RETRIEVER_NOTE in out  # KB note still emitted (legacy path)
    assert "<web>FAKE</web>" in out  # web block appended
    assert calls == [("S", ["q1", "q2"])]


def test_web_only_when_use_kb_false(monkeypatch):
    """use_kb=False + web=True → web block only, no KB placeholder."""
    calls = []

    async def fake(session, queries):
        calls.append(queries)
        return "<web>x</web>"

    monkeypatch.setattr(tools_mod, "_run_web_search", fake)
    out = _run(use_kb=False, web=True, queries=["q"], session="S")
    assert out == "<web>x</web>"  # no KB placeholder, only web
    assert calls == [["q"]]


def test_no_retriever_note_replaces_old_placeholder_constant():
    """The old ``_PLACEHOLDER_NOTE`` is gone — replaced by
    ``_NO_RETRIEVER_NOTE``. Constant hygiene."""
    assert not hasattr(tools_mod, "_PLACEHOLDER_NOTE")
    assert hasattr(tools_mod, "_NO_RETRIEVER_NOTE")


# -------- C5 hybrid path --------


def test_hybrid_path_returns_kb_block_with_chunks():
    """hybrid_retriever wired + KB on + queries → real KB block with
    the reranked chunks formatted."""
    chunks = [
        _chunk(content_md="chunk one text"),
        _chunk(content_md="chunk two text"),
    ]
    hybrid = _fake_hybrid(
        recall_returns=chunks,
        rerank_returns=chunks,
    )
    out = _run(
        queries=["装饰器用法"],
        hybrid_retriever=hybrid,
        selected_material_ids=[uuid.uuid4()],
    )

    # KB block present with the anchor query
    assert "[混合检索] 关键词:" in out
    assert "装饰器用法" in out
    # Chunks serialized
    assert "chunk one text" in out
    assert "chunk two text" in out
    # Wrapped in <kb>...</kb> so the next actor can parse
    assert "<kb>" in out
    assert "</kb>" in out
    # The fake was actually called
    hybrid.recall_and_fuse.assert_awaited_once()
    hybrid.rerank.assert_called_once()


def test_hybrid_path_passes_selected_material_ids_as_scope():
    """``selected_material_ids`` becomes a tuple on ScopeFilter (R2:
    preserves None vs [] vs non-empty)."""
    selected = [uuid.uuid4(), uuid.uuid4()]
    hybrid = _fake_hybrid(
        recall_returns=[_chunk()],
        rerank_returns=[_chunk()],
    )
    _run(
        queries=["q"],
        hybrid_retriever=hybrid,
        selected_material_ids=selected,
    )

    hybrid.recall_and_fuse.assert_awaited_once()
    _args, _kwargs = hybrid.recall_and_fuse.call_args
    # args = (queries, scope, pool_top_n=50); scope is positional
    assert _args[0] == ["q"]
    scope = _args[1]
    # ScopeFilter was constructed with a tuple (not list)
    assert scope.material_ids == tuple(selected)
    assert scope.material_ids is not selected  # tuple was materialized


def test_hybrid_path_no_selected_materials_passes_none_scope():
    """``selected_material_ids=None`` → ScopeFilter(material_ids=None)
    (R2 strict-empty)."""
    hybrid = _fake_hybrid(
        recall_returns=[_chunk()],
        rerank_returns=[_chunk()],
    )
    _run(
        queries=["q"],
        hybrid_retriever=hybrid,
        selected_material_ids=None,
    )

    _args, _kwargs = hybrid.recall_and_fuse.call_args
    scope = _args[1]
    assert scope.material_ids is None


def test_hybrid_path_uses_first_query_for_rerank():
    """Selection doc §6.5: rerank only with the *original* query. The
    runner passes queries[0] to rerank (NOT the full queries list)."""
    hybrid = _fake_hybrid(
        recall_returns=[_chunk()],
        rerank_returns=[_chunk()],
    )
    _run(
        queries=["original", "rewritten-1", "rewritten-2"],
        hybrid_retriever=hybrid,
        selected_material_ids=None,
    )

    hybrid.rerank.assert_called_once()
    args, _kwargs = hybrid.rerank.call_args
    assert args[0] == "original"  # first query only
    # second arg = candidates = the recall pool
    assert isinstance(args[1], list)


def test_hybrid_path_empty_recall_returns_helpful_note():
    """recall_and_fuse returns [] → KB block says "未召回到匹配素材"."""
    hybrid = _fake_hybrid(recall_returns=[], rerank_returns=[])
    out = _run(queries=["niche term"], hybrid_retriever=hybrid)

    assert "未召回到匹配素材" in out
    # rerank still called (with []) but harmless
    hybrid.rerank.assert_called_once()


def test_hybrid_path_recall_exception_falls_back_to_helpful_note(caplog):
    """R5/R6: recall_and_fuse raise → return helpful note + log
    warning (never block the write)."""
    hybrid = _fake_hybrid(recall_raises=RuntimeError("DB down"))

    with caplog.at_level("WARNING", logger="app.infrastructure.langgraph.tools"):
        out = _run(queries=["q"], hybrid_retriever=hybrid)

    assert "召回失败" in out
    assert any("recall_and_fuse failed" in r.message for r in caplog.records)
    # rerank NOT called (recall failed before rerank)
    hybrid.rerank.assert_not_called()


def test_hybrid_path_no_queries_returns_empty_without_recall():
    """hybrid_retriever wired but no queries → return "" (no KB block,
    no recall fired — saving budget)."""
    hybrid = _fake_hybrid(
        recall_returns=[_chunk()],
        rerank_returns=[_chunk()],
    )
    out = _run(queries=[], hybrid_retriever=hybrid)

    assert out == ""
    hybrid.recall_and_fuse.assert_not_called()
    hybrid.rerank.assert_not_called()


def test_hybrid_path_combined_with_web_block(monkeypatch):
    """Hybrid path + web search → KB block + <web> block, both
    returned as ToolMessage."""
    chunks = [_chunk(content_md="kb content")]
    hybrid = _fake_hybrid(
        recall_returns=chunks,
        rerank_returns=chunks,
    )

    async def fake_web(session, queries):
        return "<web>FAKE</web>"

    monkeypatch.setattr(tools_mod, "_run_web_search", fake_web)

    out = _run(
        queries=["q1", "q2"],
        hybrid_retriever=hybrid,
        session="S",
        web=True,
        selected_material_ids=[uuid.uuid4()],
    )

    assert "<kb>" in out
    assert "kb content" in out
    assert "<web>FAKE</web>" in out


def test_hybrid_path_score_in_kb_block():
    """``_format_retrieved_chunks`` surfaces the rerank score when
    present (so the next actor's debug/audit hooks see it)."""
    chunk = _chunk(
        content_md="scored",
        rrf_score=0.123,
        rerank_score=0.987,
    )
    hybrid = _fake_hybrid(
        recall_returns=[chunk],
        rerank_returns=[chunk],
    )
    out = _run(queries=["q"], hybrid_retriever=hybrid)

    assert "score=" in out
    assert "0.987" in out  # rerank_score takes priority over rrf_score


def test_hybrid_path_rrf_score_fallback_when_no_rerank():
    """When rerank_score is None (reranker skipped, R5), format falls
    back to rrf_score so the audit signal isn't lost."""
    chunk = _chunk(content_md="x", rrf_score=0.456, rerank_score=None)
    hybrid = _fake_hybrid(
        recall_returns=[chunk],
        rerank_returns=[chunk],
    )
    out = _run(queries=["q"], hybrid_retriever=hybrid)

    assert "score=" in out
    assert "0.4560" in out


def test_format_retrieved_chunks_empty():
    """``_format_retrieved_chunks`` with empty list returns the
    "未召回到匹配素材" note (no <kb> wrapper)."""
    out = tools_mod._format_retrieved_chunks([], query="q")
    assert "未召回到匹配素材" in out
    assert "<kb>" not in out


def test_format_retrieved_chunks_with_one_chunk_wrapped():
    """Non-empty chunks are wrapped in <kb>...</kb>."""
    out = tools_mod._format_retrieved_chunks([_chunk(content_md="hello")], query="q")
    assert "<kb>" in out
    assert "</kb>" in out
    assert "hello" in out


# -------- build_tool_node signature --------


def test_build_tool_node_accepts_hybrid_retriever():
    """``build_tool_node`` new kwarg ``hybrid_retriever`` is wired
    through to the runner."""
    from app.infrastructure.langgraph.tools import build_tool_node

    hybrid = _fake_hybrid(
        recall_returns=[_chunk()],
        rerank_returns=[_chunk()],
    )
    # No session needed for hybrid-only path (web not enabled)
    node = build_tool_node(
        session=None,  # type: ignore[arg-type]
        hybrid_retriever=hybrid,
        use_knowledge_base=True,
        web_search_enabled=False,
    )
    assert node is not None