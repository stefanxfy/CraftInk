"""LangGraph StateGraph — US5 refactor (Steps 13 + 14).

Compiles the reflection loop with the reflexion-shaped topology:

    START → seed_retrieve → draft → execute_tools → reflect
                                                  ↓        ↑
                                                router    │
                                                  ↓        │
                                                (END | rewrite) → execute_tools → reflect

The three ``execute_tools`` nodes are the same ``ToolNode`` callable
registered under different names (reflexion dual-purpose: each actor's
output-schema tool-call — ``DraftArticle`` / ``CritiqueDraft`` / ``RewriteArticle`` —
is dispatched to the retrieval runner by name; the runner reads only
``retrieval_queries`` and ignores the schema's other fields). Empty query
lists produce an empty ToolMessage (harmless). The loop terminator is the
unchanged ``router`` (FR-012: ai_score ≥ threshold / round_index ≥ budget /
consecutive_failures ≥ 2).

Persists checkpoints via PostgresSaver keyed by ``thread_id = str(run_id)``.
The wrapper emits events for DRAFT_GENERATED / REFLECTION_COMPLETED /
ARTICLE_WAITING_REVIEW / TASK_FAILED by detecting the actor node name +
``K_*`` partial-state keys — that contract is preserved so the WS bridge
keeps working.
"""
from __future__ import annotations

import functools
import logging
import operator
import uuid
from typing import Annotated, Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.events.event_store import SQLEventStore
from app.adapters.events.envelope import TaskEventEnvelope
from app.adapters.llm.reasoning import DEFAULT_ADAPTER, ProviderAdapter
from app.infrastructure.events.publish import publish_task_event
from app.infrastructure.langgraph.checkpoint import checkpoint_context
from app.infrastructure.langgraph.nodes._state import (
    K_CONSECUTIVE_FAILURES,
    K_CURRENT_ARTICLE_VERSION_ID,
    K_CURRENT_PARAGRAPHS,
    K_MAX_REFLECTION_ROUNDS,
    K_MESSAGES,
    K_NEXT_NODE,
    K_REFLECTION_HISTORY_IDS,
    K_REFLECTION_ROUND,
    K_ROUND_INDEX,
    K_RUN_ID,
    K_SCORE_THRESHOLD_PASS,
    K_SELECTED_MATERIAL_IDS,
    K_FULL_INJECT,
    K_TASK_ID,
    K_TASK_STATUS,
    K_TERMINAL_DECISION,
    K_TOPIC,
    K_USE_KNOWLEDGE_BASE,
    K_WEB_SEARCH_ENABLED,
    NodeContext,
)
from app.infrastructure.langgraph.nodes.generate_draft import (
    generate_draft,
    seed_retrieve,
)
from app.infrastructure.langgraph.nodes.reflect import reflect
from app.infrastructure.langgraph.nodes.rewrite import rewrite
from app.infrastructure.langgraph.nodes.router import (
    NEXT_FAILED,
    NEXT_REWRITE,
    NEXT_WAIT_REVIEW,
    route,
)
from app.infrastructure.langgraph.tools import build_tool_node
from app.infrastructure.prompts.cache import cache as prompt_cache

logger = logging.getLogger(__name__)


# Event type constants — match contracts/README.md §3 事件清单.
_EVT_DRAFT_GENERATED = "DRAFT_GENERATED"
_EVT_REFLECTION_STARTED = "REFLECTION_STARTED"
_EVT_REFLECTION_COMPLETED = "REFLECTION_COMPLETED"
_EVT_ARTICLE_WAITING_REVIEW = "ARTICLE_WAITING_REVIEW"
_EVT_TASK_FAILED = "TASK_FAILED"


# -------- graph state schema --------


class _GraphState(TypedDict, total=False):
    """TypedDict schema so LangGraph retains every channel across nodes."""

    task_id: uuid.UUID
    run_id: uuid.UUID
    topic: str
    llm_provider_config_id: Any
    max_reflection_rounds: int
    score_threshold_pass: int
    use_knowledge_base: bool
    web_search_enabled: bool
    paragraph_mode: bool
    selected_material_ids: list[Any]
    task_status: str
    retrieved_chunks: list[Any]
    web_results: list[Any]
    current_article_version_id: Any
    current_paragraphs: list[Any]
    reflection_round: dict[str, Any]
    reflection_history_ids: list[Any]
    round_index: int
    consecutive_failures: int
    terminal_decision: str
    draft_version_index: int
    _prev_ai_score: Any
    _next_node: str
    # US5 refactor: append-only message history (情景记忆). The add_messages
    # reducer makes LangGraph APPEND actor AIMessages + execute_tools
    # ToolMessages and serialise BaseMessage objects through the PostgresSaver
    # checkpoint. Coexists with the K_* control-plane keys above.
    messages: Annotated[list, add_messages]
    style_description: str
    rework_suggestion: str
    rework_base_paragraphs: list
    # Task-level long-term memory (历次用户纠正 + AI 反思), seeded by
    # draft_only and folded into the drafter/rewriter system prompt by
    # build_system_message.
    task_memory: str
    # FR-020: per-call usage dicts accumulate via operator.add so every
    # actor's usage_metadata lands in the final snapshot for SQLUsageRecorder.
    _usage_accum: Annotated[list, operator.add]


# -------- graph construction --------


def _build_inner_graph(
    provider: BaseChatModel,
    checkpointer: Any,
    ctx: NodeContext,
    tool_node: Any,
) -> Any:
    """Compile the StateGraph with ``ctx`` bound into each node + a shared
    ``tool_node`` registered under three names (execute_tools_draft /
    _reflect / _rewrite) for the reflexion dual-purpose dispatch.
    """
    builder = StateGraph(_GraphState)
    builder.add_node("seed_retrieve", functools.partial(seed_retrieve, ctx=ctx))
    builder.add_node("draft", functools.partial(generate_draft, ctx=ctx))
    builder.add_node("reflect", functools.partial(reflect, ctx=ctx))
    builder.add_node("router", functools.partial(route, ctx=ctx))
    builder.add_node("rewrite", functools.partial(rewrite, ctx=ctx))
    # Three execute_tools nodes — same ToolNode callable, fixed outgoing
    # edges. ToolNode dispatches by the last AIMessage's tool_call name to
    # the retrieval runner registered under that name.
    builder.add_node("execute_tools_draft", tool_node)
    builder.add_node("execute_tools_reflect", tool_node)
    builder.add_node("execute_tools_rewrite", tool_node)

    builder.add_edge(START, "seed_retrieve")
    builder.add_edge("seed_retrieve", "draft")
    builder.add_edge("draft", "execute_tools_draft")
    builder.add_edge("execute_tools_draft", "reflect")
    builder.add_edge("reflect", "execute_tools_reflect")
    builder.add_edge("execute_tools_reflect", "router")
    builder.add_conditional_edges(
        "router",
        _pick_next_node,
        {
            NEXT_REWRITE: "rewrite",
            NEXT_WAIT_REVIEW: END,
            NEXT_FAILED: END,
        },
    )
    builder.add_edge("rewrite", "execute_tools_rewrite")
    builder.add_edge("execute_tools_rewrite", "reflect")

    return builder.compile(checkpointer=checkpointer)


def _pick_next_node(state: dict[str, Any]) -> str:
    return state.get(K_NEXT_NODE) or NEXT_WAIT_REVIEW


def build_graph(
    provider: BaseChatModel,
    checkpointer: Any,
    ctx: NodeContext,
    tool_node: Any,
) -> Any:
    return _build_inner_graph(provider, checkpointer, ctx, tool_node)


# -------- runner --------


async def _emit(
    session: AsyncSession,
    *,
    event_store: SQLEventStore,
    task_id: uuid.UUID,
    run_id: uuid.UUID,
    type_: str,
    payload: dict[str, Any],
) -> None:
    """Persist + fan-out one task event.

    Goes through ``publish_task_event`` so the DB row AND the in-process
    publisher both fire — the WS hub's live tail only sees envelopes the
    publisher pushes, so bypassing it (the earlier bug) silently broke
    real-time updates. Callers can ignore the returned envelope.
    """
    envelope = TaskEventEnvelope(
        event_id=str(uuid.uuid4()),
        task_id=str(task_id),
        run_id=str(run_id),
        type=type_,
        sequence=0,  # EventStore overrides
        occurred_at="",  # EventStore overrides
        payload=dict(payload or {}),
    )
    await publish_task_event(envelope, event_store=event_store)


async def run_reflection_graph(
    *,
    session: AsyncSession,
    provider: BaseChatModel,
    task_id: uuid.UUID,
    run_id: uuid.UUID,
    initial_state: dict[str, Any],
    thread_id: str | None = None,
    adapter: ProviderAdapter | None = None,
) -> dict[str, Any]:
    """Run the full reflection graph for one ``TaskRun``."""
    from app.adapters.persistence.paragraph_repository import ParagraphRepositoryImpl
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ArticleVersionRepositoryImpl,
        ReflectionRoundRepositoryImpl,
        TaskRunRepositoryImpl,
    )

    task_repo = ArticleTaskRepositoryImpl(session)
    run_repo = TaskRunRepositoryImpl(session)
    version_repo = ArticleVersionRepositoryImpl(session)
    paragraph_repo = ParagraphRepositoryImpl(session)
    reflection_repo = ReflectionRoundRepositoryImpl(session)
    event_store = SQLEventStore(session)

    # Cancel-race guard: skip if the task already terminated.
    task = await task_repo.get(task_id)
    if task is None:
        return {"status": "MISSING"}
    if task.is_terminal:
        logger.info(
            "graph: task %s already terminal (%s); skipping run %s",
            task_id, task.status, run_id,
        )
        return {"status": task.status, "skipped": True}

    # NOTE: run-lifecycle start (task.start / run.start) + the single
    # RUN_STARTED event are owned by the CALLER (draft_only), not here.
    # Emitting them in the graph caused a duplicate RUN_STARTED on every
    # fresh run (graph + draft_only each fired one). The graph only runs
    # nodes + emits node-level events (DRAFT_GENERATED / REFLECTION_* /
    # ARTICLE_WAITING_REVIEW / TASK_FAILED). By the time we get here the
    # task is already RUNNING (draft_only started it) — or, on resume,
    # was already RUNNING from the first pass.
    ctx = NodeContext(
        session=session,
        provider=provider,
        adapter=adapter or DEFAULT_ADAPTER,
        task_repo=task_repo,
        run_repo=run_repo,
        version_repo=version_repo,
        paragraph_repo=paragraph_repo,
        reflection_repo=reflection_repo,
        event_store=event_store,
    )

    # Per-task prompt reload. Admin edits land in ``system_config`` via
    # the FastAPI process; the worker's in-process cache is a stale
    # snapshot from its own boot (process-local, no cross-worker pub/sub
    # — see app/infrastructure/prompts/cache.py). Reloading here, right
    # before the graph runs, means every actor in THIS task sees the
    # latest admin-edited prompts (role_line / rubric /
    # schema_description) without a worker restart. Failure is
    # non-fatal: cache.get falls back to the registry default.
    try:
        await prompt_cache.load(session=session)
    except Exception as exc:  # noqa: BLE001 — never block a run on cache refresh
        logger.warning(
            "graph: prompt cache reload failed for run=%s: %s", run_id, exc,
        )

    # Per-run ToolNode with the task's scoped retrieval. Built here (not
    # inside _build_inner_graph) because the session + scope are runtime
    # values, not graph-construction values.
    selected = initial_state.get(K_SELECTED_MATERIAL_IDS) or task.selected_material_ids or None
    use_kb = bool(initial_state.get(K_USE_KNOWLEDGE_BASE, task.use_knowledge_base))
    web_enabled = bool(initial_state.get(K_WEB_SEARCH_ENABLED, task.web_search_enabled))
    # Phase C / C6 — full_inject branch. True (default, legacy behaviour)
    # → seed_retrieve ships the full corpus and the runner returns the
    # no-op note. False → seed_retrieve emits a topic-only seed and the
    # runner uses HybridRetriever to fetch on demand (R2/R3 required).
    full_inject = bool(initial_state.get(K_FULL_INJECT, task.full_inject))

    # Build the hybrid_retriever ONLY when full_inject=False (C6). For
    # full_inject=True the runner falls back to the no-op note (selection
    # doc §6.10) — building a HybridRetriever we'd never call just
    # costs the bge-m3 + bge-reranker model load.
    hybrid_retriever = None
    if not full_inject and use_kb:
        # Lazy import: the retriever pulls FlagEmbedding + sqlalchemy
        # which we don't want loaded for full_inject=True runs (they
        # never reach the retrieval path).
        from app.adapters.knowledge.bm25_tokeniser import tokenise_for_bm25  # noqa: F401 — eager-loads jieba
        from app.adapters.knowledge.embedding_service import EmbeddingService
        from app.adapters.retrieval.bm25_retriever import BM25Retriever
        from app.adapters.retrieval.bge_reranker import default_reranker
        from app.adapters.retrieval.dense_retriever import DenseRetriever
        from app.adapters.retrieval.hybrid_retriever import HybridRetriever
        from app.adapters.persistence.knowledge_repository import (
            MaterialRepositoryImpl,
        )

        embedder = EmbeddingService.default()
        repo = MaterialRepositoryImpl(session)
        hybrid_retriever = HybridRetriever(
            dense=DenseRetriever(session, repo, embedder),
            bm25=BM25Retriever(repo),
            reranker=default_reranker(),
        )

    tool_node = build_tool_node(
        session,
        selected_material_ids=list(selected) if selected else None,
        hybrid_retriever=hybrid_retriever,
        use_knowledge_base=use_kb,
        web_search_enabled=web_enabled,
    )

    graph = None
    cfg: dict[str, Any] = {"configurable": {"thread_id": thread_id or str(run_id)}}
    last_reflection_emitted_for: list[uuid.UUID] = []
    last_article_version_id: uuid.UUID | None = None
    snapshot = None

    try:
        async with checkpoint_context() as checkpointer:
            graph = build_graph(provider, checkpointer, ctx, tool_node)
            state: dict[str, Any] = dict(initial_state)
            state.setdefault(K_RUN_ID, run_id)
            state.setdefault(K_TASK_ID, task_id)
            state.setdefault(K_TOPIC, "")
            state.setdefault(K_USE_KNOWLEDGE_BASE, True)
            state.setdefault(K_WEB_SEARCH_ENABLED, False)
            state.setdefault(K_FULL_INJECT, True)
            state.setdefault(K_MAX_REFLECTION_ROUNDS, 5)
            state.setdefault(K_SCORE_THRESHOLD_PASS, 90)
            state.setdefault(K_ROUND_INDEX, 1)
            state.setdefault(K_CONSECUTIVE_FAILURES, 0)
            state.setdefault(K_REFLECTION_HISTORY_IDS, [])
            state.setdefault(K_MESSAGES, [])  # append-only; draft_only seeds the system message

            async for step in graph.astream(state, config={**cfg, "recursion_limit": 50}):
                for node_name, partial in step.items():
                    if not isinstance(partial, dict):
                        continue
                    # Track the latest article version across BOTH draft and
                    # rewrite — both emit a new K_CURRENT_ARTICLE_VERSION_ID in
                    # their partial. rewrite does NOT re-emit DRAFT_GENERATED
                    # (only the `draft` node owns that event), but we must still
                    # advance ``last_article_version_id`` so a subsequent
                    # reflect's REFLECTION_COMPLETED carries the rewrite's
                    # version id, not the stale draft one. Without this the WS
                    # bridge invalidated the *previous* version's
                    # reflection-rounds cache and the new version's AI self-score
                    # never refreshed live (it appeared only after a manual page
                    # refresh).
                    vid = partial.get(K_CURRENT_ARTICLE_VERSION_ID)
                    if vid is not None and vid != last_article_version_id:
                        last_article_version_id = vid
                        if node_name == "draft":
                            await _emit(
                                session, event_store=event_store,
                                task_id=task_id, run_id=run_id,
                                type_=_EVT_DRAFT_GENERATED,
                                payload={"article_version_id": str(vid)},
                            )

                    # REFLECTION_COMPLETED — triggered by the `reflect` node
                    # emitting a new K_REFLECTION_ROUND.id.
                    refl = partial.get(K_REFLECTION_ROUND) or {}
                    rid = refl.get("id")
                    if (
                        node_name == "reflect"
                        and rid is not None
                        and rid not in last_reflection_emitted_for
                    ):
                        last_reflection_emitted_for.append(rid)
                        round_index = int(partial.get(K_ROUND_INDEX) or 0)
                        await _emit(
                            session, event_store=event_store,
                            task_id=task_id, run_id=run_id,
                            type_=_EVT_REFLECTION_COMPLETED,
                            payload={
                                "round_index": round_index,
                                "ai_score": refl.get("ai_score"),
                                "needs_optimization": refl.get("needs_optimization"),
                                "reflection_round_id": rid,
                                # Carry the version id so the WS bridge can
                                # invalidate the right reflection-rounds cache
                                # without depending on a stale detail cache
                                # (rework race: detail's latest_version lags
                                # the event, so the old code invalidated the
                                # previous version's rounds and the rework
                                # version's AI self-score never refreshed).
                                "article_version_id": (
                                    str(last_article_version_id) if last_article_version_id else None
                                ),
                            },
                        )

            snapshot = await graph.aget_state(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.exception("graph: unexpected failure: %s", exc)
        task.fail("GRAPH_FAILED", str(exc))
        await task_repo.update(task)
        await _emit(
            session, event_store=event_store,
            task_id=task_id, run_id=run_id,
            type_=_EVT_TASK_FAILED,
            payload={"code": "GRAPH_FAILED", "message": str(exc)},
        )
        return {"status": "FAILED", "error": str(exc)}

    final = snapshot.values if snapshot else initial_state
    decision = final.get(K_TERMINAL_DECISION) or (
        "FAILED" if final.get(K_TASK_STATUS) == "FAILED" else "WAITING_REVIEW"
    )

    fresh = await task_repo.get(task_id)
    if fresh is not None and not fresh.is_terminal:
        if decision == "FAILED":
            fresh.fail("REFLECTION_EXHAUSTED", "2 consecutive failures or budget hit")
        else:
            fresh.request_review()
        await task_repo.update(fresh)

    # Terminalize the run alongside the task. Without this the run stayed
    # RUNNING (set by draft_only.run.start) even after the graph finished,
    # so latest_run showed "运行中" while the task was WAITING_REVIEW /
    # FAILED — a confusing mismatch. APPROVE/rework already terminalize
    # idempotently (already-terminal → skipped), so stamping the terminal
    # status here is safe.
    finished_run = await run_repo.get(run_id)
    if finished_run is not None and finished_run.status not in {
        "COMPLETED",
        "FAILED",
        "CANCELLED",
    }:
        if decision == "FAILED":
            finished_run.fail("REFLECTION_EXHAUSTED", "2 consecutive failures or budget hit")
        else:
            finished_run.complete()
        await run_repo.update(finished_run)

    # FR-020: aggregate per-call usage captured by the actor nodes and
    # persist one row per run via SQLUsageRecorder. The recorder's
    # ``normalize`` handles the openai-style {"prompt_tokens",
    # "completion_tokens", "total_tokens"} dict that langchain surfaces
    # on ``AIMessage.usage_metadata``.
    usage_entries: list[dict[str, Any]] = list(final.get("_usage_accum") or [])
    if usage_entries:
        try:
            from app.adapters.infrastructure.usage_recorder import SQLUsageRecorder

            recorder = SQLUsageRecorder(session)
            model_name = getattr(provider, "model_name", "") or ""
            provider_name = getattr(provider, "name", None) or "openai"
            for entry in usage_entries:
                # Map langchain's input/output → openai prompt/completion
                # for the recorder's dialect dispatcher.
                response_payload = {
                    "usage": {
                        "prompt_tokens": int(entry.get("prompt_tokens", 0)),
                        "completion_tokens": int(entry.get("completion_tokens", 0)),
                        "total_tokens": int(entry.get("total_tokens", 0)),
                    },
                    "model": model_name,
                }
                # FR-020: ``elapsed_ms`` is measured locally by the actor
                # (sum across retries inside invoke_structured) and stashed
                # on the AIMessage, so we forward it here instead of
                # hardcoding 0. The previous bug made the UI's "累计耗时"
                # tile always render "—" no matter how long the call took.
                elapsed_ms = int(entry.get("elapsed_ms", 0) or 0)
                metric = recorder.normalize(
                    run_id=run_id,
                    provider_name=provider_name,
                    response=response_payload,
                    elapsed_ms=elapsed_ms,
                    model_name=model_name,
                )
                await recorder.record(metric)
        except Exception as exc:  # noqa: BLE001 — usage persistence is best-effort
            logger.warning("graph: usage recorder failed: {}", exc)
        await session.flush()

    if decision == "FAILED":
        await _emit(
            session, event_store=event_store,
            task_id=task_id, run_id=run_id,
            type_=_EVT_TASK_FAILED,
            payload={"code": "REFLECTION_EXHAUSTED", "message": "stop conditions hit"},
        )
    else:
        # REVIEW stage: the run reached human-review; persist a terminal
        # COMPLETED marker so the timeline shows the 待审核 stage after a
        # page refresh. No model CoT for this synthetic stage.
        from datetime import datetime, timezone

        from app.domain.task.stage import TaskRunStage

        now = datetime.now(timezone.utc)
        await ctx.stage_repo.add(
            TaskRunStage(
                task_id=task_id,
                run_id=run_id,
                stage_type="REVIEW",
                stage_key="REVIEW",
                status="COMPLETED",
                article_version_id=final.get(K_CURRENT_ARTICLE_VERSION_ID),
                result_summary={
                    "article_version_id": str(final.get(K_CURRENT_ARTICLE_VERSION_ID) or ""),
                },
                started_at=now,
                finished_at=now,
            )
        )
        await _emit(
            session, event_store=event_store,
            task_id=task_id, run_id=run_id,
            type_=_EVT_ARTICLE_WAITING_REVIEW,
            payload={
                "article_version_id": str(final.get(K_CURRENT_ARTICLE_VERSION_ID) or ""),
                "ai_review": None,
            },
        )

    return {
        "status": decision,
        "article_version_id": final.get(K_CURRENT_ARTICLE_VERSION_ID),
        "reflection_round_ids": final.get(K_REFLECTION_HISTORY_IDS) or [],
    }


__all__ = ["build_graph", "run_reflection_graph"]