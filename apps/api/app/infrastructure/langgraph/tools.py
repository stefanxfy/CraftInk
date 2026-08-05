"""LangGraph retrieval tool — real hybrid retrieval + real web search.

Phase C / C5: the previous KB path returned a fixed placeholder because
``seed_retrieve`` already full-fetches every selected-material chunk into
the first HumanMessage. Phase C introduces *hybrid retrieval* (C1–C4):
``HybridRetriever.recall_and_fuse`` runs the dense + BM25 recall pipeline
and ``HybridRetriever.rerank`` re-orders the candidates with the
BgeReranker. The retrieval runner is now the tool the LLM actually calls
when it wants fresh chunk content for an emitted query (selection doc
§6.5 — the LLM's emitted queries are the rerank seed, not a "kill the
LLM's curiosity" hint).

The web search path is unchanged: when ``web_enabled`` the runner runs
REAL searches via the orchestrator and returns hits as a ``<web>``-bounded
block. The KB path and the web path are independent and may both fire on
the same call — the blocks are joined with a blank line.

The ToolNode + runner remain required because LangGraph needs every
actor ``tool_call`` answered by a ``ToolMessage`` (strict providers
reject the next turn otherwise).

Phase C / C6 note: when ``full_inject=True`` on an ArticleTask, the
``seed_retrieve`` node already shipped the full selected-material chunks
into the first HumanMessage. The state_graph wires a ``hybrid_retriever``
built on the per-request session + scope only when ``full_inject=False``
(selection doc §6.10). With no hybrid_retriever, the runner falls back
to a "no-op" note that mirrors the old placeholder behaviour — but
that's now C6's job, not the runner's.
"""
from __future__ import annotations

import logging
from typing import Any

from langchain_core.tools import StructuredTool
from langgraph.prebuilt import ToolNode
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.retrieval.hybrid_retriever import HybridRetriever
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.adapters.websearch.error_translate import WebSearchError
from app.application.ports.material_repository import RetrievedChunk
from app.core.settings import get_settings
from app.infrastructure.langgraph.schemas import (
    CritiqueDraft,
    DraftArticle,
    RewriteArticle,
)

logger = logging.getLogger(__name__)


# No-op note returned when the runner is invoked but no hybrid_retriever
# is wired (the full_inject path — see module docstring + C6). Tells the
# LLM that the full corpus is already in the first HumanMessage and
# further retrieval would just burn budget.
_NO_RETRIEVER_NOTE = (
    "本次写作范围内的全部素材已在首条消息中完整提供，无需重复检索。"
    "请直接基于已有素材继续。"
)


class _RetrievalArgs(BaseModel):
    """Minimal args schema for the retrieval tools.

    ToolNode validates the model's full tool-call args against this; pydantic
    ignores the extra actor-schema fields (paragraphs / issues / …) and keeps
    only ``retrieval_queries``.
    """

    retrieval_queries: list[str] = Field(default_factory=list)


async def _run_web_search(session: Any, queries: list[str]) -> str:
    """Run real web searches for ``queries`` via the orchestrator; return a
    ``<web>``-bounded block (or "" / a failure note). Never raises — search
    must not block the write."""
    if session is None or not queries:
        return ""
    settings = get_settings()
    # Lazy import — avoids pulling the persistence/adapter graph at module
    # import time (tools.py is imported early by state_graph).
    from app.adapters.persistence.web_search_repository import (
        WebSearchProviderRepositoryImpl,
    )
    from app.adapters.websearch.factory import WebSearchAdapterFactory
    from app.adapters.websearch.orchestrator import WebSearchOrchestrator

    try:
        configs = await WebSearchProviderRepositoryImpl(session).list_active_ordered_by_priority()
    except Exception as exc:  # noqa: BLE001 — never block the write on search
        logger.warning("web_search: failed to load providers: %s", exc)
        return ""
    if not configs:
        logger.info("web_search: no active provider configured; skipping")
        return ""

    orch = WebSearchOrchestrator(
        configs,
        WebSearchAdapterFactory(),
        max_retries_per_provider=settings.web_search_max_retries_per_provider,
    )
    cap = settings.web_search_max_queries_per_run
    ordered = queries[:cap] if cap > 0 else queries

    sections: list[str] = []
    failures: list[str] = []
    for q in ordered:
        try:
            hits = await orch.search(q)
        except WebSearchError as exc:
            failures.append(f"{q}({exc.code})")
            continue
        if not hits:
            continue
        lines = [f"[联网搜索] 关键词：{q}"]
        for i, h in enumerate(hits, 1):
            lines.append(f"  {i}. {h.title}\n     URL: {h.url}\n     摘要: {h.snippet}")
        sections.append("\n".join(lines))

    if not sections:
        return f"[联网搜索失败：{'; '.join(failures)}]" if failures else ""
    body = "\n\n".join(sections)
    note = (
        f"（部分查询失败：{'; '.join(failures)}；以下为成功结果）"
        if failures
        else "（以下为联网搜索结果，仅供参考；请在正文引用处标注来源 URL。）"
    )
    return f"<web>\n{note}\n{body}\n</web>"


# ---------------------------------------------------------------------------
# Format helpers — the runner returns a tool-message string. The hybrid
# pipeline produces ``RetrievedChunk`` instances which we serialise into
# a markdown block the next actor can consume (selection doc §6.5).
# ---------------------------------------------------------------------------


def _format_retrieved_chunks(
    chunks: list[RetrievedChunk],
    *,
    query: str,
) -> str:
    """Format the reranked chunks as a ``<kb>``-bounded markdown block.

    Mirrors the seed_retrieve human-message format so the LLM doesn't
    have to learn a new shape between full-inject and hybrid paths.
    """
    if not chunks:
        return (
            f"[混合检索] 关键词:{query}\n"
            "（未召回到匹配素材；请基于已有素材继续，必要时考虑补充素材。）"
        )
    lines: list[str] = [f"[混合检索] 关键词:{query}（共 {len(chunks)} 条）"]
    for i, c in enumerate(chunks, 1):
        # chunk.content_md is the passage text; we surface ordinal for the
        # reviewer's reference (chunk_id is opaque to the LLM).
        score = c.rerank_score if c.rerank_score is not None else c.rrf_score
        score_str = f"score={score:.4f}" if score is not None else ""
        lines.append(
            f"  {i}. [{c.material_id}] ord={c.ordinal} {score_str}\n"
            f"     {c.content_md}"
        )
    return "<kb>\n" + "\n".join(lines) + "\n</kb>"


# ---------------------------------------------------------------------------
# Retrieval runner — the async function the StructuredTool wraps.
# ---------------------------------------------------------------------------


def _make_retrieval_runner(
    selected_material_ids: list[Any] | None,
    hybrid_retriever: HybridRetriever | None,
    *,
    use_kb: bool = True,
    web_enabled: bool = False,
    session: Any = None,
):
    """Build the async runner a StructuredTool wraps.

    Args:
        selected_material_ids: scope of the per-run retrieval. ``None``
            ⇒ ``ScopeFilter(material_ids=None)`` (strict-empty per R2 —
            the repo's SQL will dispatch to whole-corpus or zero-row
            based on the dataclass semantics).
        hybrid_retriever: the orchestrator built by the state_graph from
            the per-request session + scope. ``None`` ⇒ the full_inject
            path (C6); the runner returns the no-op note. The retriever
            already owns its embedder internally — no separate ``embedder``
            kwarg is accepted here (C9 dead-code cleanup: the previous
            signature compat parameter was unused by every caller).
        use_kb: KB on/off (defaults True). When False, the runner
            never invokes hybrid retrieval, even if a retriever is
            wired (search remains useful, KB retrieval is not).
        web_enabled: when True, web-search block is appended to the
            KB result (or returned alone when use_kb is False).
        session: the per-request AsyncSession — used by the web-search
            sub-routine (the hybrid retriever holds its own session
            reference, so this session is web-only).
    """

    async def _run(retrieval_queries: list[str], **_kwargs: Any) -> str:
        # Defensive: skip whitespace-only entries (legacy test pins this).
        queries = [
            q for q in (retrieval_queries or [])
            if isinstance(q, str) and q.strip()
        ]

        blocks: list[str] = []

        if queries and use_kb:
            if hybrid_retriever is None:
                # C6 full_inject path — corpus is already in the first
                # HumanMessage, no fresh retrieval is needed.
                logger.debug(
                    "retrieval runner: %d queries emitted, but hybrid_retriever "
                    "is None (full_inject path) — returning no-op note",
                    len(queries),
                )
                blocks.append(_NO_RETRIEVER_NOTE)
            else:
                # Hybrid path — RRF over dense + BM25, then rerank with
                # the *original* (first) query only (selection doc §6.5).
                scope = ScopeFilter(
                    material_ids=tuple(selected_material_ids)
                    if selected_material_ids
                    else None
                )
                try:
                    pool = await hybrid_retriever.recall_and_fuse(
                        queries, scope, pool_top_n=50,
                    )
                except Exception as exc:  # noqa: BLE001 — never block the write
                    logger.warning(
                        "retrieval runner: hybrid recall_and_fuse failed (%s); "
                        "returning empty KB block",
                        exc,
                    )
                    blocks.append(
                        "[混合检索] 召回失败（详见日志）；请基于已有素材继续。"
                    )
                else:
                    # ``HybridRetriever.rerank`` is `async def` (kept async
                    # for interface consistency even though the underlying
                    # BgeReranker.compute_scores is a sync torch forward) —
                    # MUST await, else ``reranked`` is a coroutine and
                    # ``_format_retrieved_chunks`` raises TypeError on len().
                    reranked = await hybrid_retriever.rerank(
                        queries[0], pool, top_k=10,
                    )
                    # Use queries[0] as the "primary" anchor for the
                    # block heading — the reranker scored everything
                    # against that one query, so it's the semantic
                    # centre of the result.
                    blocks.append(
                        _format_retrieved_chunks(reranked, query=queries[0])
                    )

        if web_enabled and queries:
            web_block = await _run_web_search(session, queries)
            if web_block:
                blocks.append(web_block)

        return "\n\n".join(b for b in blocks if b)

    return _run


def build_tool_node(
    session: AsyncSession,
    *,
    selected_material_ids: list[Any] | None = None,
    hybrid_retriever: HybridRetriever | None = None,
    use_knowledge_base: bool = True,
    web_search_enabled: bool = False,
) -> ToolNode:
    """Build the per-run ``execute_tools`` ToolNode.

    Registers one tool under each actor-schema name so the model's
    ``DraftArticle`` / ``CritiqueDraft`` / ``RewriteArticle`` tool-calls are
    dispatched to the same runner. The runner returns a real KB block
    (hybrid retrieval + rerank) when ``hybrid_retriever`` is wired, the
    no-op full-inject note otherwise, plus the ``<web>`` block when
    web search is enabled. All blocks flow back as a ToolMessage for
    the next actor.

    Note: the previous ``embedder`` kwarg was removed in C9 (Phase C
    dead-code cleanup) — the hybrid retriever owns its own embedder;
    no caller was actually passing one.
    """
    runner = _make_retrieval_runner(
        selected_material_ids,
        hybrid_retriever,
        use_kb=use_knowledge_base,
        web_enabled=web_search_enabled,
        session=session,
    )
    tools = [
        StructuredTool(
            name=DraftArticle.__name__,
            description=(
                "Run hybrid retrieval + rerank against the task's KB scope, "
                "returning a fresh chunk block for the LLM to consume."
            ),
            coroutine=runner,
            args_schema=_RetrievalArgs,
        ),
        StructuredTool(
            name=CritiqueDraft.__name__,
            description=(
                "Run hybrid retrieval + rerank against the task's KB scope "
                "(critique path)."
            ),
            coroutine=runner,
            args_schema=_RetrievalArgs,
        ),
        StructuredTool(
            name=RewriteArticle.__name__,
            description=(
                "Run hybrid retrieval + rerank against the task's KB scope "
                "(rewrite path)."
            ),
            coroutine=runner,
            args_schema=_RetrievalArgs,
        ),
    ]
    return ToolNode(tools)


__all__ = [
    "build_tool_node",
    "_make_retrieval_runner",
    "_NO_RETRIEVER_NOTE",
    "_format_retrieved_chunks",
]