"""T106 — LangGraph StopConditionRouter stop-condition unit tests (US5 / FR-012).

The router (``app/infrastructure/langgraph/nodes/router.py``) is a pure
function ``async (state, ctx) -> partial_state``. These tests exercise
every branch of the FR-012 stop logic without touching the database:

  1. ``total_retrieval_queries >= MAX_TOTAL_QUERIES`` → NEXT_WAIT_REVIEW (runaway guard)
  2. ``consecutive_failures >= 2``                    → NEXT_FAILED (+ task_status FAILED)
  3. ``needs_optimization == False``                  → NEXT_WAIT_REVIEW
  4. ``round_index >= max_reflection_rounds``         → NEXT_WAIT_REVIEW (budget hit)
  5. none of the above                               → NEXT_REWRITE

Precedence: retrieval-budget cap > failures > needs_optimization > budget.
``ai_score`` is no longer a stop condition — it persists on the round for
the reviewer to consult but does not gate the loop. The regression test
``test_high_score_but_still_needs_optimization_continues_rewrite`` pins
this: a high score plus an LLM-emitted "still needs optimization" must
NOT short-circuit to WAITING_REVIEW.

No mocks — the router reads its inputs from a plain dict and returns a
plain dict. ``ctx`` is unused (the router signature keeps it for graph
binding uniformity), so we pass ``None``.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.infrastructure.langgraph.nodes import router as router_mod
from app.infrastructure.langgraph.nodes._state import (
    K_CONSECUTIVE_FAILURES,
    K_MAX_REFLECTION_ROUNDS,
    K_REFLECTION_ROUND,
    K_ROUND_INDEX,
    K_SCORE_THRESHOLD_PASS,
    K_TASK_STATUS,
    K_TERMINAL_DECISION,
)


pytestmark = pytest.mark.asyncio


def _state(**overrides):
    # Default ``needs_optimization=True`` (continue rewriting). Tests that
    # want the stop branch override it to False. ai_score kept as a separate
    # field so the high-score regression case can assert it's preserved
    # while NOT triggering a stop on its own.
    base = {
        K_REFLECTION_ROUND: {"ai_score": None, "needs_optimization": True},
        K_SCORE_THRESHOLD_PASS: 90,
        K_ROUND_INDEX: 0,
        K_MAX_REFLECTION_ROUNDS: 5,
        K_CONSECUTIVE_FAILURES: 0,
    }
    base.update(overrides)
    return base


async def _route(state):
    return await router_mod.route(state, ctx=None)


# ------------------------------------------------------------------
# Stop semantics — needs_optimization is the LLM-authored stop signal
# ------------------------------------------------------------------


async def test_no_optimization_needed_stops_for_review():
    # LLM explicitly said "good enough" → stop and surface.
    result = await _route(_state(**{K_REFLECTION_ROUND: {
        "ai_score": 75,  # would not pass the bar on its own
        "needs_optimization": False,
    }}))
    assert result["_next_node"] == router_mod.NEXT_WAIT_REVIEW
    assert result[K_TERMINAL_DECISION] == "WAITING_REVIEW"
    assert K_TASK_STATUS not in result  # review, not failure


async def test_optimization_satisfied_even_with_low_score_stops_for_review():
    # The opposite assertion: low score alone must NOT be a stop signal;
    # the LLM's needs_optimization is what governs it.
    result = await _route(_state(**{K_REFLECTION_ROUND: {
        "ai_score": 30,
        "needs_optimization": False,
    }}))
    assert result["_next_node"] == router_mod.NEXT_WAIT_REVIEW


async def test_high_score_but_still_needs_optimization_continues_rewrite():
    """Regression for the original bug: ai_score=99 + needs_optimization=True
    must continue rewriting, NOT short-circuit on the score. This is the
    whole reason needs_optimization was introduced — the LLM may emit a
    high score while still flagging concrete issues/suggestions."""
    result = await _route(_state(**{K_REFLECTION_ROUND: {
        "ai_score": 99,           # would have triggered old `score>=threshold`
        "needs_optimization": True,  # ← the new gating field
    }}))
    assert result["_next_node"] == router_mod.NEXT_REWRITE


async def test_high_score_alone_does_not_stop_loop():
    """Stronger regression: even when score equals the threshold and budget
    remains, the absence of needs_optimization=False must keep rewriting.
    The previous test covers score>threshold; this pins the boundary."""
    result = await _route(_state(**{K_REFLECTION_ROUND: {
        "ai_score": 90,           # == default threshold (90)
        "needs_optimization": True,
    }}))
    assert result["_next_node"] == router_mod.NEXT_REWRITE


async def test_missing_optimization_flag_defaults_to_continue():
    """Backward compat: a resumed checkpoint from before needs_optimization
    existed must default to True (continue rewriting). Bounded by
    max_rounds + FAILED guard, so it cannot runaway. Critical for the
    pre-existing in-flight graph runs."""
    result = await _route(_state(**{K_REFLECTION_ROUND: {"ai_score": 95}}))
    # no needs_optimization in dict → defaults to True → rewrite
    assert result["_next_node"] == router_mod.NEXT_REWRITE


async def test_optimization_satisfied_beats_budget():
    # needs_optimization=False beats an exhausted budget — both resolve to
    # WAITING_REVIEW, but the precedence matters because the "satisfied"
    # path must NOT flip to FAILED and must emit the review decision.
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 70, "needs_optimization": False},
            K_ROUND_INDEX: 10,
            K_MAX_REFLECTION_ROUNDS: 5,
        }
    ))
    assert result["_next_node"] == router_mod.NEXT_WAIT_REVIEW
    assert K_TASK_STATUS not in result


async def test_budget_exhausted_stops_for_review():
    # needs_optimization=True (still wants work) but the budget is gone →
    # stop with what we have. ai_score preserved on the round for review.
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 60, "needs_optimization": True},
            K_ROUND_INDEX: 5,
            K_MAX_REFLECTION_ROUNDS: 5,
        }
    ))
    assert result["_next_node"] == router_mod.NEXT_WAIT_REVIEW
    assert result[K_TERMINAL_DECISION] == "WAITING_REVIEW"


async def test_no_stop_condition_continues_rewrite():
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 60, "needs_optimization": True},
            K_ROUND_INDEX: 1,
            K_MAX_REFLECTION_ROUNDS: 5,
        }
    ))
    assert result == {"_next_node": router_mod.NEXT_REWRITE}


# ------------------------------------------------------------------
# FAILED path — consecutive_failures (preserved)
# ------------------------------------------------------------------


async def test_two_consecutive_failures_routes_to_failed():
    # needs_optimization=True so the new branch doesn't preempt FAILED.
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 95, "needs_optimization": True},
            K_CONSECUTIVE_FAILURES: 2,
        }
    ))
    assert result["_next_node"] == router_mod.NEXT_FAILED
    assert result[K_TERMINAL_DECISION] == "FAILED"
    assert result[K_TASK_STATUS] == "FAILED"


async def test_failure_precedence_over_optimization_and_budget():
    # FAILED beats both needs_optimization=False AND budget. (Without this,
    # a check on consecutive_failures would race the needs_optimization stop
    # branch on a "looks good but degrading" task.)
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 99, "needs_optimization": False},
            K_ROUND_INDEX: 0,
            K_MAX_REFLECTION_ROUNDS: 10,
            K_CONSECUTIVE_FAILURES: 2,
        }
    ))
    assert result["_next_node"] == router_mod.NEXT_FAILED


async def test_single_failure_does_not_fail():
    # One bad round is recoverable — only the SECOND consecutive failure kills.
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 50, "needs_optimization": True},
            K_CONSECUTIVE_FAILURES: 1,
            K_ROUND_INDEX: 1,
            K_MAX_REFLECTION_ROUNDS: 5,
        }
    ))
    assert result["_next_node"] == router_mod.NEXT_REWRITE


# ------------------------------------------------------------------
# Retrieval-query budget cap (reflexion MAX_QUERIES equivalent)
# ------------------------------------------------------------------


def _ai_with_queries(n: int):
    """Build a fake langchain AIMessage whose tool_call carries n
    retrieval_queries (duck-typed — router only reads .tool_calls)."""
    class _AI:
        tool_calls = [{
            "name": "CritiqueDraft",
            "args": {"retrieval_queries": [f"q{i}" for i in range(n)]},
        }]
    return _AI()


async def test_query_budget_exhausted_forces_wait_review_even_when_still_optimizing():
    """A model that spams retrieval_queries must be stopped even when its
    needs_optimization=True — the cap is a runaway guard that bypasses
    the normal needs_optimization/round logic. Mirrors reflexion's
    MAX_QUERIES → END."""
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 50, "needs_optimization": True},
            K_ROUND_INDEX: 1,
            K_MAX_REFLECTION_ROUNDS: 5,
            "messages": [_ai_with_queries(router_mod.MAX_TOTAL_QUERIES)],
        }
    ))
    assert result["_next_node"] == router_mod.NEXT_WAIT_REVIEW
    assert result[K_TERMINAL_DECISION] == "WAITING_REVIEW"


async def test_query_budget_not_triggered_below_cap_allows_rewrite():
    """Below the cap, normal routing resumes (rewrite when needs_optimization=True)."""
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 50, "needs_optimization": True},
            K_ROUND_INDEX: 1,
            K_MAX_REFLECTION_ROUNDS: 5,
            "messages": [_ai_with_queries(router_mod.MAX_TOTAL_QUERIES - 1)],
        }
    ))
    assert result["_next_node"] == router_mod.NEXT_REWRITE


async def test_query_budget_counts_across_multiple_actor_messages():
    """The cap is cumulative across every AIMessage in the channel, not
    per-call — three rounds of 4 queries each (=12) trips it."""
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 60, "needs_optimization": True},
            K_ROUND_INDEX: 3,
            K_MAX_REFLECTION_ROUNDS: 5,
            "messages": [_ai_with_queries(4), _ai_with_queries(4), _ai_with_queries(4)],
        }
    ))
    assert result["_next_node"] == router_mod.NEXT_WAIT_REVIEW


async def test_query_budget_guarded_against_malformed_tool_calls():
    """Missing args / non-dict tool_calls contribute 0 — a transient parse
    issue can never falsely trip the cap (matches reflexion's defensiveness)."""
    class _Bad:
        tool_calls = [{"name": "X"}, {"args": "not-a-dict"}, {}]
    result = await _route(_state(
        **{
            K_REFLECTION_ROUND: {"ai_score": 50, "needs_optimization": True},
            K_ROUND_INDEX: 1,
            K_MAX_REFLECTION_ROUNDS: 5,
            "messages": [_Bad()],
        }
    ))
    assert result["_next_node"] == router_mod.NEXT_REWRITE