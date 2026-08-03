"""ReflectNode — US5 refactor (Step 11).

Calls the chat model with ``bind_tools([CritiqueDraft])`` (forced) so the
self-eval comes back as a structured tool-call: issues / suggestions /
rewrite_summary / ai_score / reflection_summary / retrieval_queries.
Tool-calling forces the schema, so ``ai_score`` can no longer be None — the
GLM-thinking failure mode (JSON in ``reasoning_content``, ``message.content``
truncated) is structurally eliminated.

The parsed payload is run through ``redact_reflection_output`` BEFORE the
``ReflectionRound`` is persisted (FR-013 / FR-025 — raw CoT never reaches the
reviewer UI or the WS event). ``retrieval_queries`` is outside the redaction
allowlist and is dropped from the persisted round; it survives on the
``AIMessage`` (appended to the messages channel) so the ToolNode can dispatch
it for extra retrieval.

A consecutive-failure counter is updated (FR-012: ai_score decreased → +1,
else reset). The router reads it.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from app.domain.task.reflection import ReflectionRound
from app.infrastructure.langgraph.nodes._actor import invoke_structured, reasoning_from, usage_from
from app.infrastructure.langgraph.nodes._messages_prune import prune_old_article_bodies
from app.infrastructure.langgraph.nodes._state import (
    K_CONSECUTIVE_FAILURES,
    K_CURRENT_ARTICLE_VERSION_ID,
    K_MESSAGES,
    K_PREV_SCORE,
    K_REFLECTION_HISTORY_IDS,
    K_REFLECTION_ROUND,
    K_ROUND_INDEX,
    K_RUN_ID,
    K_TASK_ID,
    K_USAGE,
    NodeContext,
    build_system_message,
    fail_stage,
    finish_stage,
    role_for_reflector,
    start_stage,
)
from app.infrastructure.langgraph.schemas import CritiqueDraft
from app.infrastructure.llm.redaction import redact_reflection_output


logger = logging.getLogger(__name__)


def _coerce_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        return max(0, min(100, int(value)))
    except (TypeError, ValueError):
        return None


async def reflect(state: dict[str, Any], *, ctx: NodeContext) -> dict[str, Any]:
    run_id: uuid.UUID = state[K_RUN_ID]
    task_id: uuid.UUID = state[K_TASK_ID]
    article_version_id = state.get(K_CURRENT_ARTICLE_VERSION_ID)
    round_index = int(state.get(K_ROUND_INDEX, 1))
    messages = list(state.get(K_MESSAGES) or [])
    messages = prune_old_article_bodies(messages)

    stage = await start_stage(
        ctx,
        task_id=task_id,
        run_id=run_id,
        stage_type="REFLECT",
        stage_key=f"REFLECT_{round_index}",
        round_index=round_index,
    )
    try:
        parsed, ai = await invoke_structured(
            ctx.provider, CritiqueDraft, messages,
            tool_name="CritiqueDraft",
            system_prompt=build_system_message(state, role_for_reflector()),
            run_id=run_id,
            node_name="reflect",
            adapter=ctx.adapter,
            task_id=task_id,
        )
        assert isinstance(parsed, CritiqueDraft)

        # FR-012 (post-2026-07): needs_optimization drives the reflection-stop
        # decision. Read it from the validated pydantic object (NOT from
        # ``body``) — redaction's allowlist drops non-reflective keys, and
        # ``needs_optimization`` is a plain bool with no CoT / leak surface.
        # Same value flows into the persisted round AND the in-state
        # K_REFLECTION_ROUND so router + DB stay in lockstep.
        needs_optimization = bool(parsed.needs_optimization)

        # Redaction seam (FR-013 / FR-025): strip CoT markers + drop non-allowlisted
        # keys from the structured output before persist. The model's raw
        # thinking-mode CoT is normalized out of content by invoke_structured's
        # adapter (relocated to additional_kwargs["reasoning_content"], which
        # langchain's whitelist serializer never re-sends), so it can never
        # reach the persisted round or the reviewer UI — compliance is
        # structural, not just filtered. NOTE: that same reasoning_content is
        # separately captured (un-redacted) on the TaskRunStage row for the
        # stage timeline — single-user project, user decision 2026-07.
        body = redact_reflection_output(parsed.model_dump())

        round_obj = ReflectionRound(
            run_id=run_id,
            round_index=round_index,
            article_version_id=article_version_id,
            issues=list(body.get("issues") or []),
            suggestions=list(body.get("suggestions") or []),
            rewrite_summary=str(body.get("rewrite_summary") or ""),
            ai_score=_coerce_int(body.get("ai_score")),
            reflection_summary=str(body.get("reflection_summary") or ""),
            needs_optimization=needs_optimization,
        )
        await ctx.reflection_repo.add(round_obj)
        await ctx.session.flush()
    except Exception:
        await fail_stage(ctx, stage=stage)
        raise

    usage = usage_from(ai)
    await finish_stage(
        ctx,
        task_id=task_id,
        run_id=run_id,
        stage=stage,
        reasoning_content=reasoning_from(ai),
        result_summary={
            "reflection_round_id": str(round_obj.id),
            "ai_score": round_obj.ai_score,
            "needs_optimization": round_obj.needs_optimization,
            "issues": round_obj.issues,
            "suggestions": round_obj.suggestions,
            "rewrite_summary": round_obj.rewrite_summary,
            "reflection_summary": round_obj.reflection_summary,
        },
        reflection_round_id=round_obj.id,
        usage=usage,
    )

    # Consecutive-failure counter (FR-012: 2 → FAILED).
    prev = state.get(K_PREV_SCORE)
    cur = round_obj.ai_score
    if cur is None:
        consecutive = state.get(K_CONSECUTIVE_FAILURES, 0)
    elif prev is None or cur >= prev:
        consecutive = 0
    else:
        consecutive = int(state.get(K_CONSECUTIVE_FAILURES, 0)) + 1

    history = list(state.get(K_REFLECTION_HISTORY_IDS) or [])
    history.append(round_obj.id)

    logger.info(
        "reflect: run=%s round=%s ai_score=%s needs_optimization=%s "
        "prev_score=%s consecutive_failures=%s->%s",
        run_id, round_index, cur, needs_optimization, prev,
        state.get(K_CONSECUTIVE_FAILURES, 0), consecutive,
    )

    partial: dict[str, Any] = {
        K_MESSAGES: [ai],
        K_REFLECTION_ROUND: {
            "id": str(round_obj.id),
            "round_index": round_index,
            "issues": round_obj.issues,
            "suggestions": round_obj.suggestions,
            "rewrite_summary": round_obj.rewrite_summary,
            "ai_score": round_obj.ai_score,
            "needs_optimization": round_obj.needs_optimization,
            "reflection_summary": round_obj.reflection_summary,
        },
        K_REFLECTION_HISTORY_IDS: history,
        K_PREV_SCORE: cur,
        K_CONSECUTIVE_FAILURES: consecutive,
    }
    if usage:
        partial[K_USAGE] = [usage]
    return partial


__all__ = ["reflect"]
