"""SeedRetrieve + GenerateDraft nodes (US5 refactor — Step 10).

``seed_retrieve`` runs ONCE at graph start: it **full-fetches ALL chunks** of
the task's selected materials (no top-K, no truncation — the user already
hand-picked the materials, so re-ranking them with a weak embedder only lost
chunks) and drops them into the messages channel as a full-text HumanMessage.
This guarantees the first draft has the complete KB context (SC-002 coverage
safety). The per-actor retrieval runner is now a placeholder — full fetch
happens only here, so the corpus isn't duplicated every round.

``generate_draft`` calls the chat model with ``bind_tools([DraftArticle])``
(forced tool_choice) so it emits a structured tool-call carrying the
paragraphs + retrieval_queries. The parsed paragraphs are persisted as the
first ``ArticleVersion``. The AIMessage is appended to the messages channel
so the ToolNode can dispatch its ``retrieval_queries`` and the next actor
(reflect) sees the full draft.

No event emission here — the StateGraph wrapper owns that (it detects the
``draft`` node + ``K_CURRENT_ARTICLE_VERSION_ID`` in the partial).
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from langchain_core.messages import HumanMessage

from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.domain.knowledge.material import MaterialChunk
from app.infrastructure.langgraph.nodes._actor import invoke_structured, reasoning_from, usage_from
from app.infrastructure.langgraph.nodes._messages_prune import prune_old_article_bodies
from app.infrastructure.langgraph.nodes._persist import persist_article_version
from app.infrastructure.langgraph.nodes._react_paragraphs import react_generate_paragraphs
from app.infrastructure.langgraph.nodes._state import (
    K_CURRENT_ARTICLE_VERSION_ID,
    K_CURRENT_PARAGRAPHS,
    K_DRAFT_VERSION_INDEX,
    K_FULL_INJECT,
    K_MESSAGES,
    K_PARAGRAPH_MODE,
    K_REWORK_BASE_PARAGRAPHS,
    K_RUN_ID,
    K_SELECTED_MATERIAL_IDS,
    K_TASK_ID,
    K_TOPIC,
    K_USAGE,
    K_USE_KNOWLEDGE_BASE,
    NodeContext,
    build_system_message,
    emit_paragraph_event,
    fail_stage,
    finish_stage,
    role_for_drafter,
    start_stage,
)
from app.infrastructure.langgraph.schemas import DraftArticle

logger = logging.getLogger(__name__)

# Pagination page size for the full-fetch loop. This is a *protocol* constant
# (mirrors apps/api/app/adapters/http/routes/styles.py:352), NOT a retrieval
# truncation cap — the while-loop runs until a material's chunks are exhausted
# (user decision: 全取, no truncation). The number is just "rows per DB
# roundtrip"; raising it would not change what gets fetched, only how many
# roundtrips it takes.
_CHUNK_PAGE_SIZE = 500


# M7 overlap is sentence-granular: chunk N+1 begins with the trailing
# sentences of chunk N. Great for single-chunk retrieval (Phase C), but
# when ``seed_retrieve`` full-joins every chunk into one seed HumanMessage
# those overlapping sentences render twice. ``_strip_overlap_prefix``
# removes the duplicate head so the rendered corpus reads continuously.
_OVERLAP_STRIP_MIN = 40   # a real sentence overlap is ≥ this many chars
_OVERLAP_STRIP_MAX = 300  # chunk_overlap=80 bge-m3 tokens ≈ upper bound


def _strip_overlap_prefix(prev: str, curr: str) -> str:
    """If ``curr`` begins with a tail of ``prev`` (the M7 sentence-level
    overlap), strip that shared prefix so the seed text doesn't repeat the
    overlapping sentences. Returns ``curr`` unchanged when no clean
    suffix/prefix match is found.

    Character-level (CJK has no spaces) with a sentence-ish floor so a
    coincidental short tail (e.g. ``"。`` / ``的``) doesn't trigger a false
    strip. Scans longest-first so the real (longest) overlap wins.
    """
    if not prev or not curr:
        return curr
    upper = min(len(prev), len(curr), _OVERLAP_STRIP_MAX)
    for size in range(upper, _OVERLAP_STRIP_MIN - 1, -1):
        if prev[-size:] == curr[:size]:
            return curr[size:].lstrip()
    return curr


def _render_all_chunks_for_seed(chunks: list[MaterialChunk]) -> str:
    """Render every in-scope chunk into the seed HumanMessage body.

    No truncation (user decision: 全取不截断). Each line carries the
    ``material_chunk_id`` verbatim so the model has the chunk anchors as
    context. Article-level material tracking is captured separately via
    ``task.selected_material_ids`` (phase 2 removed per-paragraph citations).

    Overlap dedup (M7): adjacent chunks of the SAME material with
    consecutive ordinals carry the prior chunk's tail as their head — that
    head is stripped here (via ``_strip_overlap_prefix``) so the rendered
    corpus doesn't repeat the overlapping sentences. Cross-material /
    non-adjacent chunks never overlap and are rendered verbatim.

    Caller's responsibility: ensure the rendered text fits the LLM context
    window. Overflow surfaces as a provider 400 (``context_length_exceeded``)
    — accepted per user decision (no input-budget truncation in code).
    """
    if not chunks:
        return "[本次写作范围内无素材片段]"
    lines = [
        f"[本次写作范围内的全部素材片段（按 material + ordinal 排序，共 {len(chunks)} 片）]"
    ]
    prev_text = ""
    prev_material = None
    prev_ordinal = -1
    for c in chunks:
        raw = (c.content_md or "").strip()
        if c.material_id == prev_material and c.ordinal == prev_ordinal + 1:
            snippet = _strip_overlap_prefix(prev_text, raw)
        else:
            snippet = raw
        lines.append(
            f"- material_chunk_id={c.id} (material={c.material_id} "
            f"ordinal={c.ordinal}): {snippet}"
        )
        # Compare against the ORIGINAL (pre-dedup) text: chunk N+2's
        # overlap comes from N+1's real tail, not its deduped head.
        prev_text = raw
        prev_material = c.material_id
        prev_ordinal = c.ordinal
    return "\n".join(lines)


async def seed_retrieve(state: dict[str, Any], *, ctx: NodeContext) -> dict[str, Any]:
    """Full-fetch ALL chunks across the task's selected materials, once, as a
    single full-text HumanMessage.

    Replaces the old topic-query vector retrieval: the user already hand-picked
    the materials, so re-ranking them with a (weak, trigram-based) embedder
    only dropped chunks the user wanted. Now we pull every chunk of every
    selected material via ``MaterialRepository.get_chunks`` (paginated to
    exhaustion) and render them verbatim — no top-K, no truncation.

    The full fetch happens ONLY here (not in the per-actor retrieval runner);
    subsequent actors see these chunks via the messages channel history, and
    their ``retrieval_queries`` get a placeholder ToolMessage (the runner no
    longer re-fetches — that would duplicate the whole corpus every round).

    Degradation: ``use_knowledge_base=False`` / empty scope / no chunks → an
    empty context note is still emitted so ``generate_draft`` always has a
    user-turn to respond to. An empty ``selected_material_ids`` no longer
    falls back to whole-corpus search (intentional — scope is now strict).

    Phase C / C6 — ``full_inject`` branch
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    When ``task.full_inject is False`` (C6 path), the retrieval runner uses
    ``HybridRetriever`` on every retrieval_queries tool call. The seed
    HumanMessage therefore does NOT ship the full corpus — we emit a short
    topic-only message so the LLM still has a user-turn to anchor on, and
    the runner handles all retrieval work. This is required for R2 (large
    projects, GB-scale source) and R3 (topic retrieval across a directory)
    where stuffing the corpus would exceed the context window.
    """
    topic = str(state.get(K_TOPIC, "") or "")
    use_kb = bool(state.get(K_USE_KNOWLEDGE_BASE, True))
    selected = state.get(K_SELECTED_MATERIAL_IDS) or None
    # Phase C / C6 — read the task-level retrieval mode (default True so
    # legacy state checkpoints without this key keep current behaviour).
    full_inject = bool(state.get(K_FULL_INJECT, True))

    chunks: list[MaterialChunk] = []
    # full_inject=False → skip the full fetch. The runner (state_graph)
    # already wired a HybridRetriever that will pull on demand.
    if use_kb and topic.strip() and selected and full_inject:
        repo = MaterialRepositoryImpl(ctx.session)
        # Paginate each material to exhaustion (mirrors styles.py:351-361).
        # get_chunks already returns rows ordered by ordinal ASC, and we
        # iterate materials in selected-list order, so the aggregate is
        # naturally (material order, then ordinal) — no re-sort needed.
        for mid in selected:
            offset = 0
            while True:
                page = await repo.get_chunks(
                    mid, limit=_CHUNK_PAGE_SIZE, offset=offset
                )
                if not page:
                    break
                chunks.extend(page)
                if len(page) < _CHUNK_PAGE_SIZE:
                    break
                offset += _CHUNK_PAGE_SIZE
        if chunks:
            logger.info(
                "seed_retrieve: loaded %d chunks across %d materials",
                len(chunks),
                len(selected),
            )

    body = _render_all_chunks_for_seed(chunks)
    if full_inject and chunks:
        content = f"主题：{topic}\n\n{body}"
        # 给 KB 块打标签：内容包在 <kb>...</kb> 边界内，并用 additional_kwargs
        # 显式标注这是参考资料而非指令。这样系统提示里"引用材料约定"那一段
        # 才有可对应的结构化目标，模型也更容易把 KB 与当前 tool schema 区分开。
        # 不修改 content 内部 KB 文本本身，只做包封 + 元数据。
        wrapped_content = f"<kb>\n{content}\n</kb>"
        extra_kwargs = {
            "source": "kb_reference",
            "is_instruction": False,
        }
    elif full_inject:
        # full_inject=True but no chunks (empty scope / no KB) → empty KB note.
        content = f"主题：{topic}\n\n{body}"
        wrapped_content = f"<kb>\n{content}\n</kb>"
        extra_kwargs = {
            "source": "kb_reference",
            "is_instruction": False,
        }
    else:
        # full_inject=False → topic-only seed; the runner handles retrieval.
        # No <kb> wrapper (no KB shipped); just the topic as the seed turn.
        wrapped_content = f"主题：{topic}"
        extra_kwargs = {
            "source": "topic_seed",
            "is_instruction": False,
            "full_inject": False,
        }
        logger.info(
            "seed_retrieve: full_inject=False, skipping full KB fetch; "
            "runner will use HybridRetriever on demand"
        )

    messages = [
        HumanMessage(
            content=wrapped_content,
            additional_kwargs=extra_kwargs,
        ),
    ]
    # 返工：附上上一版正文作为改写基础（不包 <kb>——它是要改进的对象，
    # 不是参考素材）。drafter/rewriter 据此 + 返工建议改进，而非从头重写。
    rework_base = state.get(K_REWORK_BASE_PARAGRAPHS) or []
    if rework_base:
        prev_text = "\n\n".join(rework_base)
        messages.append(
            HumanMessage(
                content=(
                    "<previous_version>\n以下是上一版正文。本次为返工：请以它为基础，"
                    "结合系统提示中的「返工建议」进行改进，产出改进后的完整正文，"
                    "不要从头重写。\n\n"
                    f"{prev_text}\n</previous_version>"
                ),
                additional_kwargs={"source": "rework_base", "is_instruction": False},
            ),
        )
    return {K_MESSAGES: messages}


async def generate_draft(state: dict[str, Any], *, ctx: NodeContext) -> dict[str, Any]:
    run_id: uuid.UUID = state[K_RUN_ID]
    task_id: uuid.UUID = state[K_TASK_ID]
    messages = list(state.get(K_MESSAGES) or [])
    messages = prune_old_article_bodies(messages)

    stage = await start_stage(
        ctx,
        task_id=task_id,
        run_id=run_id,
        stage_type="DRAFT",
        stage_key="DRAFT",
    )
    try:
        system_prompt = build_system_message(state, role_for_drafter())
        if state.get(K_PARAGRAPH_MODE):
            # ReAct 分段模式: 节点内循环逐段生成,拼完整再 persist。聚合 AIMessage
            # 形状与 DraftArticle 一致,对 reflect / ToolNode 完全透明。每段就绪时
            # emit PARAGRAPH_STREAMED (前端逐段浮现,拼完 DRAFT_GENERATED 对账)。

            async def _emit_paragraph(para: dict[str, Any]) -> None:
                await emit_paragraph_event(
                    ctx, task_id=task_id, run_id=run_id, paragraph=para,
                )

            paragraphs, ai, usage = await react_generate_paragraphs(
                provider=ctx.provider,
                adapter=ctx.adapter,
                messages=messages,
                tool_name="DraftArticle",
                system_prompt=system_prompt,
                run_id=run_id,
                task_id=task_id,
                node_name="generate_draft",
                emit_paragraph=_emit_paragraph,
            )
        else:
            parsed, ai = await invoke_structured(
                ctx.provider, DraftArticle, messages,
                tool_name="DraftArticle",
                system_prompt=system_prompt,
                run_id=run_id,
                node_name="generate_draft",
                adapter=ctx.adapter,
                task_id=task_id,
            )
            assert isinstance(parsed, DraftArticle)  # invoke_structured guarantees the schema

            paragraphs: list[dict[str, Any]] = [p.model_dump() for p in parsed.paragraphs]
            if not paragraphs:
                from app.domain.shared.errors import ValidationError

                raise ValidationError("LLM draft produced no paragraphs")
            usage = usage_from(ai)

        version = await persist_article_version(
            run_id=run_id,
            title=str(state.get(K_TOPIC, ""))[:512],
            paragraphs=paragraphs,
        )
    except Exception:
        # Mark the stage FAILED (best-effort) then re-raise so the graph's
        # TASK_FAILED path still fires with the real error.
        await fail_stage(ctx, stage=stage)
        raise
    await finish_stage(
        ctx,
        task_id=task_id,
        run_id=run_id,
        stage=stage,
        reasoning_content=reasoning_from(ai),
        result_summary={
            "article_version_id": str(version.id),
            "version_index": version.version_index,
            "title": version.title,
            "paragraph_count": len(paragraphs),
        },
        article_version_id=version.id,
        usage=usage,
    )

    partial: dict[str, Any] = {
        K_MESSAGES: [ai],
        K_CURRENT_ARTICLE_VERSION_ID: version.id,
        K_CURRENT_PARAGRAPHS: paragraphs,
        K_DRAFT_VERSION_INDEX: version.version_index,
    }
    if usage:
        partial[K_USAGE] = [usage]
    return partial


__all__ = ["seed_retrieve", "generate_draft"]
