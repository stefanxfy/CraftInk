"""RewriteNode — US5 refactor (Step 12).

Calls the chat model with ``bind_tools([RewriteArticle])`` (forced) to emit a
revised article as a structured tool-call. The new ``ArticleVersion`` reuses
the SAME stable ``paragraph_id``s as the prior version (FR-011). Because the
model now sees the FULL message history (system + retrieved chunks + prior
draft + prior reflection incl. issues AND suggestions), the rewrite is no
longer "blind" — it addresses the actual critique instead of just the
suggestions field.

The AIMessage is appended to messages (carrying ``retrieval_queries`` for the
ToolNode). ``round_index`` bumps here so the router's budget check fires
(FR-012).
"""
from __future__ import annotations

import uuid
from typing import Any

from app.domain.shared.errors import ValidationError
from app.infrastructure.langgraph.nodes._actor import invoke_structured, reasoning_from, usage_from
from app.infrastructure.langgraph.nodes._messages_prune import prune_old_article_bodies
from app.infrastructure.langgraph.nodes._persist import persist_article_version
from app.infrastructure.langgraph.nodes._react_paragraphs import react_generate_paragraphs
from app.infrastructure.langgraph.nodes._state import (
    K_CURRENT_ARTICLE_VERSION_ID,
    K_CURRENT_PARAGRAPHS,
    K_MESSAGES,
    K_PARAGRAPH_MODE,
    K_ROUND_INDEX,
    K_RUN_ID,
    K_TASK_ID,
    K_TOPIC,
    K_USAGE,
    NodeContext,
    build_system_message,
    emit_paragraph_event,
    fail_stage,
    finish_stage,
    role_for_rewriter,
    start_stage,
)
from app.infrastructure.langgraph.schemas import RewriteArticle


async def rewrite(state: dict[str, Any], *, ctx: NodeContext) -> dict[str, Any]:
    run_id: uuid.UUID = state[K_RUN_ID]
    task_id: uuid.UUID = state[K_TASK_ID]
    round_index = int(state.get(K_ROUND_INDEX, 1))
    messages = list(state.get(K_MESSAGES) or [])
    messages = prune_old_article_bodies(messages)

    # stage_key/round_index use the round_index BEFORE the +1 bump below, so
    # the REWRITE stage aligns with its sibling REFLECT_{round_index} in the
    # UI grouping.
    stage = await start_stage(
        ctx,
        task_id=task_id,
        run_id=run_id,
        stage_type="REWRITE",
        stage_key=f"REWRITE_{round_index}",
        round_index=round_index,
    )
    try:
        system_prompt = build_system_message(state, role_for_rewriter())
        prior_ids = [p.get("paragraph_id") for p in (state.get(K_CURRENT_PARAGRAPHS) or [])]
        if state.get(K_PARAGRAPH_MODE):
            # ReAct 分段改写: 逐段生成,循环内按 prior_ids 对齐保 FR-011。
            async def _emit_paragraph(para: dict[str, Any]) -> None:
                await emit_paragraph_event(
                    ctx, task_id=task_id, run_id=run_id, paragraph=para,
                )

            paragraphs, ai, usage = await react_generate_paragraphs(
                provider=ctx.provider,
                adapter=ctx.adapter,
                messages=messages,
                tool_name="RewriteArticle",
                system_prompt=system_prompt,
                run_id=run_id,
                task_id=task_id,
                node_name="rewrite",
                prior_ids=prior_ids,
                log_extra={"round_index": round_index},
                emit_paragraph=_emit_paragraph,
            )
        else:
            parsed, ai = await invoke_structured(
                ctx.provider, RewriteArticle, messages,
                tool_name="RewriteArticle",
                system_prompt=system_prompt,
                run_id=run_id,
                node_name="rewrite",
                log_extra={"round_index": round_index},
                adapter=ctx.adapter,
                task_id=task_id,
            )
            assert isinstance(parsed, RewriteArticle)

            paragraphs: list[dict[str, Any]] = [p.model_dump() for p in parsed.paragraphs]
            if not paragraphs:
                raise ValidationError("LLM rewrite produced no paragraphs")

            # FR-011: preserve paragraph_ids from the prior version when the LLM
            # omits/shuffles them. The deterministic provider keeps them; a real
            # provider might not. (Ordinal is NOT patched here — ``model_dump()``
            # always includes it via the schema default, so the old ``i + 1``
            # fallback never fired. ``persist_article_version`` now assigns
            # authoritative sequential ordinals from list position.)
            for i, p in enumerate(paragraphs):
                if not p.get("paragraph_id") and i < len(prior_ids) and prior_ids[i]:
                    p["paragraph_id"] = prior_ids[i]
            usage = usage_from(ai)

        version = await persist_article_version(
            run_id=run_id,
            title=str(state.get(K_TOPIC, ""))[:512],
            paragraphs=paragraphs,
        )
    except Exception:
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
        },
        article_version_id=version.id,
        usage=usage,
    )

    partial: dict[str, Any] = {
        K_MESSAGES: [ai],
        K_CURRENT_ARTICLE_VERSION_ID: version.id,
        K_CURRENT_PARAGRAPHS: paragraphs,
        # Each rewrite consumes one reflection budget (FR-012).
        K_ROUND_INDEX: round_index + 1,
    }
    if usage:
        partial[K_USAGE] = [usage]
    return partial


__all__ = ["rewrite"]
