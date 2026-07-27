"""Unit tests for _collect_task_memory (task-level long-term memory, L2+F1).

Pins the aggregation contract:
  - 用户历次纠正 = REQUEST_REWORK reviews' rework_suggestion (fallback
    comment), EXCEPT the one driving THIS rework run (latest_for_task when
    its decision is REQUEST_REWORK) — that one is already injected verbatim
    as ``rework_suggestion`` by build_system_message, so including it here
    would duplicate.
  - AI 历次反思 = reflection rounds' issues + suggestions.
  - exact-string dedup (cross-source + within-source), oldest-first.
  - recency-weighted truncation at _TASK_MEMORY_MAX_CHARS (2000); a single
    over-budget entry → prefix fallback (never silently lose all memory).
  - "" when nothing to surface (build_system_message then omits the segment).

The two repositories are monkeypatched, so no DB is needed — this tests the
aggregation logic only. The repo joins themselves are covered by the
integration suite.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.infrastructure.langgraph.draft_only import (  # noqa: E402
    _TASK_MEMORY_MAX_CHARS,
    _collect_task_memory,
)


def _tid() -> uuid.UUID:
    return uuid.uuid4()


def _review(decision: str, suggestion: str = "", comment: str = "", score: int = 70):
    return SimpleNamespace(
        decision=decision,
        rework_suggestion=suggestion,
        comment=comment,
        score=score,
    )


def _round(issues=None, suggestions=None):
    return SimpleNamespace(issues=issues or [], suggestions=suggestions or [])


class _FakeReviewRepo:
    def __init__(self, latest, listings):
        self._latest = latest
        self._list = listings

    async def latest_for_task(self, task_id):  # noqa: ARG002
        return self._latest

    async def list_for_task(self, task_id):  # noqa: ARG002
        return list(self._list)


class _FakeReflectionRepo:
    def __init__(self, listings):
        self._list = listings

    async def list_for_task(self, task_id):  # noqa: ARG002
        return list(self._list)


def _patch(monkeypatch, *, review_latest=None, review_list=None, rounds=None):
    """Wire the two fakes into the draft_only import path."""
    monkeypatch.setattr(
        "app.adapters.persistence.task_repository.ReviewRepositoryImpl",
        lambda session: _FakeReviewRepo(review_latest, review_list or []),
    )
    monkeypatch.setattr(
        "app.adapters.persistence.task_repository.ReflectionRoundRepositoryImpl",
        lambda session: _FakeReflectionRepo(rounds or []),
    )


# ------------------------------------------------------------------
# 空数据
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_when_no_history(monkeypatch):
    _patch(monkeypatch)
    assert await _collect_task_memory(None, _tid()) == ""


@pytest.mark.asyncio
async def test_empty_when_only_approve_reviews(monkeypatch):
    """APPROVE review 不构成"纠正"，不该进任务记忆。"""
    _patch(monkeypatch, review_list=[_review("APPROVE", score=95, comment="很好")])
    assert await _collect_task_memory(None, _tid()) == ""


# ------------------------------------------------------------------
# 用户历次纠正
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_corrections_aggregated_oldest_first(monkeypatch):
    driving = _review("REQUEST_REWORK", "本次返工建议")  # 触发本次返工 → 排除
    listings = [
        _review("REQUEST_REWORK", "早期反馈A"),
        _review("REQUEST_REWORK", "早期反馈B"),
        _review("APPROVE", "通过的不该出现", score=95),
        driving,
    ]
    _patch(monkeypatch, review_latest=driving, review_list=listings)
    out = await _collect_task_memory(None, _tid())
    assert "早期反馈A" in out and "早期反馈B" in out
    assert "本次返工建议" not in out  # 触发本次返工的那条已被 rework 段注入
    assert "通过的不该出现" not in out  # APPROVE 不进
    assert out.index("早期反馈A") < out.index("早期反馈B")  # oldest-first
    assert "用户历次反馈" in out


@pytest.mark.asyncio
async def test_latest_is_approve_so_nothing_excluded(monkeypatch):
    """latest 是 APPROVE（本次不是返工）时，所有 REQUEST_REWORK 建议都保留。"""
    listings = [_review("REQUEST_REWORK", "纠正X")]
    _patch(
        monkeypatch,
        review_latest=_review("APPROVE", score=92),
        review_list=listings,
    )
    out = await _collect_task_memory(None, _tid())
    assert "纠正X" in out


@pytest.mark.asyncio
async def test_suggestion_falls_back_to_comment(monkeypatch):
    listings = [_review("REQUEST_REWORK", suggestion="", comment="用comment代替")]
    _patch(monkeypatch, review_list=listings)
    out = await _collect_task_memory(None, _tid())
    assert "用comment代替" in out


# ------------------------------------------------------------------
# AI 历次反思
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ai_reflection_issues_and_suggestions_aggregated(monkeypatch):
    rounds = [_round(issues=["事实缺失"], suggestions=["补数据源"])]
    _patch(monkeypatch, rounds=rounds)
    out = await _collect_task_memory(None, _tid())
    assert "事实缺失" in out and "补数据源" in out
    assert "AI 历次反思" in out


# ------------------------------------------------------------------
# 去重
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exact_dedup_within_user_corrections(monkeypatch):
    listings = [
        _review("REQUEST_REWORK", "重复条目"),
        _review("REQUEST_REWORK", "重复条目"),
        _review("REQUEST_REWORK", "重复条目"),
    ]
    _patch(monkeypatch, review_list=listings)
    out = await _collect_task_memory(None, _tid())
    assert out.count("重复条目") == 1


@pytest.mark.asyncio
async def test_exact_dedup_across_sources(monkeypatch):
    """同一段文字既在 review suggestion 又在 reflection issue → 只留一次。"""
    listings = [_review("REQUEST_REWORK", "跨源重复")]
    rounds = [_round(issues=["跨源重复"])]
    _patch(monkeypatch, review_list=listings, rounds=rounds)
    out = await _collect_task_memory(None, _tid())
    assert out.count("跨源重复") == 1


# ------------------------------------------------------------------
# 截断（最近优先）+ 单条超长保底
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recency_weighted_truncation_drops_oldest(monkeypatch):
    """超 budget 时砍最旧条目、保留最近条目。两条悬殊数据：旧的巨大、
    新的小 → 砍掉旧的巨条目后新的保留。"""
    monkeypatch.setattr(
        "app.infrastructure.langgraph.draft_only._TASK_MEMORY_MAX_CHARS", 300
    )
    rounds = [_round(issues=["旧条目" * 100, "新条目"])]
    _patch(monkeypatch, rounds=rounds)
    out = await _collect_task_memory(None, _tid())
    assert len(out) <= 300
    assert "新条目" in out  # 最近保留
    assert "旧条目" not in out  # 最旧的巨条目被砍


@pytest.mark.asyncio
async def test_single_overlong_entry_prefix_fallback(monkeypatch):
    """单条即超 budget 时，返回其前缀片段，不至于完全失忆。"""
    monkeypatch.setattr(
        "app.infrastructure.langgraph.draft_only._TASK_MEMORY_MAX_CHARS", 300
    )
    huge = "超长" * 1000  # 单条远超 300
    rounds = [_round(issues=[huge])]
    _patch(monkeypatch, rounds=rounds)
    out = await _collect_task_memory(None, _tid())
    assert len(out) == 300
    assert "超长" in out


def test_default_budget_is_2000():
    """软上限契约 = 2000 字符（用户 2026-07-25 拍板）。"""
    assert _TASK_MEMORY_MAX_CHARS == 2000
