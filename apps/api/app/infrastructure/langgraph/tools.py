"""LangGraph retrieval tool — KB placeholder + real web search.

KB path: the per-actor retrieval runner returns a fixed placeholder because
``seed_retrieve`` already full-fetches every selected-material chunk into the
first HumanMessage (re-ranking them with a weak embedder only dropped chunks
the user wanted).

Web search path (``web_search_enabled=True``): when the actor emits
``retrieval_queries`` the runner runs REAL searches via the
``WebSearchOrchestrator`` (failover across configured providers — Bocha /
Tavily / ...) and returns the hits as a ``<web>``-bounded block. That block
becomes a ToolMessage in the messages channel, so the NEXT actor (reflect /
rewrite) reads the search results and improves on them — the reflexion
pattern (see examples/codes/react-agent-reflexion: draft → execute_tools →
revise). Search never blocks the write: provider-load / search failures
degrade to a note (or empty), never an exception.

The ToolNode + runner remain required because LangGraph needs every actor
``tool_call`` answered by a ``ToolMessage`` (strict providers reject the next
turn otherwise).
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from langchain_core.tools import StructuredTool
from langgraph.prebuilt import ToolNode
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.knowledge.embedding_service import EmbeddingService
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl  # noqa: F401 — kept for caller-signature compat + future rollback
from app.adapters.websearch.error_translate import WebSearchError
from app.core.settings import get_settings
from app.infrastructure.langgraph.schemas import (
    CritiqueDraft,
    DraftArticle,
    RewriteArticle,
)

logger = logging.getLogger(__name__)


# KB placeholder — returned when the model emitted queries AND the KB is in
# use. Tells the model the full corpus is already in the first HumanMessage
# (seeded by seed_retrieve), so it should not expect fresh retrieval results
# and should not re-issue the same queries (which would just burn budget).
_PLACEHOLDER_NOTE = (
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


def _make_retrieval_runner(use_kb: bool, web_enabled: bool, session: Any):
    """Build the async runner a StructuredTool wraps.

    KB path: placeholder (full corpus seeded by seed_retrieve). Web path: real
    search via ``_run_web_search``; the ``<web>`` block lands in the messages
    channel as a ToolMessage so the next actor (reflect/rewrite) consumes it.
    """

    async def _run(retrieval_queries: list[str], **_kwargs: Any) -> str:
        queries = [
            q for q in (retrieval_queries or [])
            if isinstance(q, str) and q.strip()
        ]
        blocks: list[str] = []
        if queries and use_kb:
            logger.debug(
                "retrieval runner: %d queries emitted, returning KB placeholder "
                "(full scope already seeded by seed_retrieve)",
                len(queries),
            )
            blocks.append(_PLACEHOLDER_NOTE)
        if web_enabled and queries:
            web_block = await _run_web_search(session, queries)
            if web_block:
                blocks.append(web_block)
        return "\n\n".join(b for b in blocks if b)

    return _run


def build_tool_node(
    session: AsyncSession,  # noqa: ARG001 — used by the runner (web search), kept in signature for callers
    *,
    embedder: EmbeddingService | None = None,  # noqa: ARG001 — unused now
    selected_material_ids: list[uuid.UUID] | None = None,  # noqa: ARG001 — unused now
    use_knowledge_base: bool = True,
    web_search_enabled: bool = False,
) -> ToolNode:
    """Build the per-run ``execute_tools`` ToolNode.

    Registers one tool under each actor-schema name so the model's
    ``DraftArticle`` / ``CritiqueDraft`` / ``RewriteArticle`` tool-calls are
    dispatched to the same runner. The runner returns the KB placeholder (full
    corpus already seeded) plus, when web search is enabled, real search hits
    as a ``<web>`` block — both flow back as a ToolMessage for the next actor.
    """
    runner = _make_retrieval_runner(use_knowledge_base, web_search_enabled, session)
    tools = [
        StructuredTool(
            name=DraftArticle.__name__,
            description="Acknowledge the draft's retrieval queries (KB seeded; web hits returned when enabled).",
            coroutine=runner,
            args_schema=_RetrievalArgs,
        ),
        StructuredTool(
            name=CritiqueDraft.__name__,
            description="Acknowledge the critique's retrieval queries (KB seeded; web hits returned when enabled).",
            coroutine=runner,
            args_schema=_RetrievalArgs,
        ),
        StructuredTool(
            name=RewriteArticle.__name__,
            description="Acknowledge the rewrite's retrieval queries (KB seeded; web hits returned when enabled).",
            coroutine=runner,
            args_schema=_RetrievalArgs,
        ),
    ]
    return ToolNode(tools)


__all__ = ["build_tool_node"]
