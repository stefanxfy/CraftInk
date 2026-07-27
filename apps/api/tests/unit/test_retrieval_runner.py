"""Unit tests for the retrieval runner (KB placeholder + web search dispatch).

After the web-search integration the runner: returns the KB placeholder when
queries are emitted + KB on; runs REAL web searches via ``_run_web_search``
when ``web_enabled`` (mocked here) and appends a ``<web>`` block; stays empty
on no queries / no session.
"""
from __future__ import annotations

import asyncio

from app.infrastructure.langgraph import tools as tools_mod
from app.infrastructure.langgraph.tools import _PLACEHOLDER_NOTE, _make_retrieval_runner


def _run(use_kb, web, queries, session=None):
    runner = _make_retrieval_runner(use_kb, web, session)
    return asyncio.run(runner(queries))


def test_returns_placeholder_when_queries_emitted():
    out = _run(use_kb=True, web=False, queries=["LangGraph 用法", "reflection"])
    assert out == _PLACEHOLDER_NOTE
    assert "全部素材已在首条消息" in out


def test_returns_empty_when_no_queries():
    assert _run(use_kb=True, web=False, queries=[]) == ""
    # whitespace-only queries count as empty too
    assert _run(use_kb=True, web=False, queries=["   "]) == ""


def test_web_disabled_never_searches():
    # web disabled → no web block, even with queries + session.
    assert _run(use_kb=False, web=False, queries=["q"], session="SESSION") == ""


def test_web_enabled_without_session_skips_search():
    # web enabled but session None → _run_web_search returns "" → no web block.
    assert _run(use_kb=False, web=True, queries=["q"], session=None) == ""


def test_web_enabled_invokes_run_web_search(monkeypatch):
    calls = []

    async def fake(session, queries):
        calls.append((session, list(queries)))
        return "<web>FAKE</web>"

    monkeypatch.setattr(tools_mod, "_run_web_search", fake)
    out = _run(use_kb=True, web=True, queries=["q1", "q2"], session="S")
    assert _PLACEHOLDER_NOTE in out  # KB placeholder still emitted
    assert "<web>FAKE</web>" in out  # web block appended
    assert calls == [("S", ["q1", "q2"])]


def test_web_only_when_use_kb_false(monkeypatch):
    calls = []

    async def fake(session, queries):
        calls.append(queries)
        return "<web>x</web>"

    monkeypatch.setattr(tools_mod, "_run_web_search", fake)
    out = _run(use_kb=False, web=True, queries=["q"], session="S")
    assert out == "<web>x</web>"  # no KB placeholder, only web
    assert calls == [["q"]]


def test_does_not_import_retrieve_chunks_for_query():
    """The old hybrid-retrieval function + dead constants stay gone."""
    assert not hasattr(tools_mod, "retrieve_chunks_for_query")
    assert not hasattr(tools_mod, "_format_chunks")
    assert not hasattr(tools_mod, "_TOP_K_PER_QUERY")
    assert not hasattr(tools_mod, "_SNIPPET_CHARS")
    assert not hasattr(tools_mod, "_MAX_QUERIES_PER_CALL")
