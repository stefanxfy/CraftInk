"""StopConditionRouter — T118 / FR-012 + query-budget guard.

Decides which node to run next based on the latest reflection + the
task's configured budget. The router is a pure function — no DB writes,
no event emission (the graph wrapper handles both).

Stop semantics (FR-012 + runaway guard):

  - ``total_retrieval_queries >= MAX_TOTAL_QUERIES``           → WAITING_REVIEW (safety cap)
  - ``consecutive_failures >= 2``                              → FAILED
  - ``needs_optimization == False``                            → WAITING_REVIEW
  - ``round_index >= max_reflection_rounds``                   → WAITING_REVIEW (budget hit)
  - otherwise                                                   → rewrite

``ai_score`` is no longer a stop condition — it still computes, persists,
and surfaces in observability for the reviewer to consult, but a high
score alone does not stop the loop. Only the LLM's explicit
``needs_optimization`` bool does (alongside the runaway / FAILED / budget
guards).

The query-budget cap (mirrors reflexion's ``MAX_QUERIES`` / ``event_loop``)
is a defence-in-depth against a model that spams ``retrieval_queries``: it
counts the cumulative queries emitted across every actor AIMessage in the
messages channel and forces a stop once the ceiling is hit, so a single
round emitting 50 queries (or many rounds each emitting a few) can never
open-endedly hammer the retrieval DB. Surfaced as WAITING_REVIEW (we have
an article; the cap just stops further iteration) — matching reflexion's
END semantics. The per-call ceiling lives in the retrieval runner
(``tools._make_retrieval_runner``); this is the run-wide ceiling.
"""
from __future__ import annotations

import logging
from typing import Any

from app.infrastructure.langgraph.nodes._state import (
    K_CONSECUTIVE_FAILURES,
    K_MAX_REFLECTION_ROUNDS,
    K_MESSAGES,
    K_REFLECTION_ROUND,
    K_ROUND_INDEX,
    K_SCORE_THRESHOLD_PASS,
    K_TASK_STATUS,
    K_TERMINAL_DECISION,
)

# Next-node tag values. The graph wrapper reads these from the returned
# state key ``_next_node``.
NEXT_REWRITE = "rewrite"
NEXT_WAIT_REVIEW = "wait_review"
NEXT_FAILED = "failed"

# Run-wide retrieval-query ceiling (reflexion MAX_QUERIES equivalent).
# Bounds the total number of retrieval_queries the model may emit across
# the whole reflection loop before the router forces a stop.
MAX_TOTAL_QUERIES = 12


logger = logging.getLogger(__name__)


def _count_retrieval_queries(messages: list[Any]) -> int:
    """Sum ``len(retrieval_queries)`` across every AIMessage tool-call in
    the messages channel.

    Defensive against missing args / malformed tool_calls (contributes 0)
    so a transient parse issue can never falsely trip the cap. Mirrors
    reflexion's ``_get_total_search_queries``.
    """
    total = 0
    for m in messages or []:
        # Duck-typed: langchain AIMessage exposes ``.tool_calls``. Other
        # message types (Human/System/Tool) have none → skipped.
        tool_calls = getattr(m, "tool_calls", None) or []
        for tc in tool_calls:
            args = tc.get("args") if isinstance(tc, dict) else None
            if not isinstance(args, dict):
                continue
            queries = args.get("retrieval_queries") or []
            if isinstance(queries, list):
                total += len(queries)
    return total


async def route(state: dict[str, Any], *, ctx) -> dict[str, Any]:
    refl = state.get(K_REFLECTION_ROUND) or {}
    score = refl.get("ai_score")
    threshold = int(state.get(K_SCORE_THRESHOLD_PASS, 90))
    # FR-012 (post-2026-07): the LLM's explicit "needs_optimization" bool
    # is the stop signal. Default True (continue) for legacy / resumed
    # checkpoints that don't carry the field — bounded by max_rounds +
    # FAILED guard so a stuck "continue" cannot runaway.
    needs_opt = bool(refl.get("needs_optimization", True))
    round_index = int(state.get(K_ROUND_INDEX, 0))
    max_rounds = int(state.get(K_MAX_REFLECTION_ROUNDS, 5))
    consecutive_failures = int(state.get(K_CONSECUTIVE_FAILURES, 0))
    total_queries = _count_retrieval_queries(state.get(K_MESSAGES) or [])

    def _log(decision: str) -> None:
        logger.info(
            "router: decision=%s score=%s threshold=%s needs_opt=%s "
            "round_index=%s max_rounds=%s consecutive_failures=%s "
            "total_queries=%s/%s",
            decision,
            score,
            threshold,
            needs_opt,
            round_index,
            max_rounds,
            consecutive_failures,
            total_queries,
            MAX_TOTAL_QUERIES,
        )

    # Runaway guard: cumulative retrieval-query ceiling hit → stop iterating.
    # Highest priority so a query-spamming model can never bypass the other
    # checks by keeping ai_score healthy.
    if total_queries >= MAX_TOTAL_QUERIES:
        logger.warning(
            "router: retrieval-query budget exhausted (%s/%s) — forcing "
            "WAITING_REVIEW to prevent runaway retrieval",
            total_queries, MAX_TOTAL_QUERIES,
        )
        _log(NEXT_WAIT_REVIEW)
        return {
            "_next_node": NEXT_WAIT_REVIEW,
            K_TERMINAL_DECISION: "WAITING_REVIEW",
        }

    # FR-012: 2 consecutive failures → FAILED.
    if consecutive_failures >= 2:
        _log(NEXT_FAILED)
        return {
            "_next_node": NEXT_FAILED,
            K_TERMINAL_DECISION: "FAILED",
            K_TASK_STATUS: "FAILED",
        }

    # FR-012 (post-2026-07): LLM declared the draft is good enough →
    # stop and surface for review. ai_score is no longer a stop condition
    # (preserved on the persisted round + observability so the reviewer
    # can still see it, but not used as a hard gate). This avoids the
    # bug where the model emits a high score plus concrete suggestions
    # and the router prematurely stopped on the score.
    if not needs_opt:
        _log(NEXT_WAIT_REVIEW)
        return {
            "_next_node": NEXT_WAIT_REVIEW,
            K_TERMINAL_DECISION: "WAITING_REVIEW",
        }

    # FR-012: budget exhausted → stop and surface what we have.
    if round_index >= max_rounds:
        _log(NEXT_WAIT_REVIEW)
        return {
            "_next_node": NEXT_WAIT_REVIEW,
            K_TERMINAL_DECISION: "WAITING_REVIEW",
        }

    # Otherwise, rewrite and reflect again.
    _log(NEXT_REWRITE)
    return {"_next_node": NEXT_REWRITE}


__all__ = ["route", "NEXT_REWRITE", "NEXT_WAIT_REVIEW", "NEXT_FAILED", "MAX_TOTAL_QUERIES"]