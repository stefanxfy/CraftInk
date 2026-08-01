"""Unit smoke for ``react_generate_paragraphs`` (paragraph_mode=True).

Drives the ReAct loop with the ``DeterministicChatModel`` stand-in so the
paragraph-by-paragraph path is covered without a real LLM. Pins:
  - the loop terminates (is_finished) and yields complete paragraphs;
  - paragraph_ids are stable + sequential (p1/p2/p3) for draft;
  - rewrite reuses ``prior_ids`` in order (FR-011);
  - the aggregated AIMessage is shaped like DraftArticle/RewriteArticle
    (transparent to reflect / ToolNode);
  - usage (FR-020) accumulates across segments.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from langchain_core.messages import HumanMessage

from app.adapters.llm.deterministic import DeterministicChatModel
from app.adapters.llm.reasoning import DEFAULT_ADAPTER
from app.infrastructure.langgraph.nodes._react_paragraphs import react_generate_paragraphs


def _seed(topic: str = "测试主题") -> list:
    return [HumanMessage(content=f"主题：{topic}")]


def test_merge_usage_sums_cached_tokens_across_segments() -> None:
    """_merge_usage must total cached_tokens (not just prompt/completion)
    so a paragraph-mode stage's 缓存率 reflects the whole loop. ``None``
    entries (a segment whose usage_from returned None) are skipped."""
    from app.infrastructure.langgraph.nodes._react_paragraphs import _merge_usage

    merged = _merge_usage([
        {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
         "cached_tokens": 40, "elapsed_ms": 500},
        {"prompt_tokens": 150, "completion_tokens": 30, "total_tokens": 180,
         "cached_tokens": 60, "elapsed_ms": 700},
        None,
    ])
    assert merged is not None
    assert merged["prompt_tokens"] == 250
    assert merged["completion_tokens"] == 50
    assert merged["total_tokens"] == 300
    assert merged["cached_tokens"] == 100
    assert merged["elapsed_ms"] == 1200


@pytest.mark.asyncio
async def test_draft_loop_produces_sequential_stable_ids() -> None:
    paragraphs, ai, usage = await react_generate_paragraphs(
        provider=DeterministicChatModel(),
        adapter=DEFAULT_ADAPTER,
        messages=_seed(),
        tool_name="DraftArticle",
        system_prompt="系统提示",
        run_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        node_name="generate_draft",
    )
    assert len(paragraphs) == 3
    assert [p["paragraph_id"] for p in paragraphs] == ["p1", "p2", "p3"]
    assert [p["ordinal"] for p in paragraphs] == [1, 2, 3]
    # 聚合 AIMessage 形状与 DraftArticle tool_call 一致 (对下游透明)
    assert ai.tool_calls[0]["name"] == "DraftArticle"
    assert len(ai.tool_calls[0]["args"]["paragraphs"]) == 3
    # usage 累加 (FR-020); cached_tokens 键始终存在 (deterministic 无 cache → 0)
    assert usage is not None
    assert usage["prompt_tokens"] > 0
    assert usage["completion_tokens"] > 0
    assert usage["cached_tokens"] >= 0


@pytest.mark.asyncio
async def test_rewrite_loop_aligns_prior_ids() -> None:
    """rewrite 分段: 循环内按 prior_ids 顺序对齐,保 FR-011 跨版本锚点。"""
    paragraphs, ai, _ = await react_generate_paragraphs(
        provider=DeterministicChatModel(),
        adapter=DEFAULT_ADAPTER,
        messages=_seed("返工主题"),
        tool_name="RewriteArticle",
        system_prompt="系统提示",
        run_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        node_name="rewrite",
        prior_ids=["prev_a", "prev_b", "prev_c"],
    )
    assert [p["paragraph_id"] for p in paragraphs] == ["prev_a", "prev_b", "prev_c"]
    assert ai.tool_calls[0]["name"] == "RewriteArticle"


@pytest.mark.asyncio
async def test_emit_paragraph_callback_fires_per_segment() -> None:
    """emit_paragraph 回调每段触发一次 (Phase 3 PARAGRAPH_STREAMED 的接入点)。"""
    emitted: list[dict] = []

    async def _emit(para: dict) -> None:
        emitted.append(para)

    await react_generate_paragraphs(
        provider=DeterministicChatModel(),
        adapter=DEFAULT_ADAPTER,
        messages=_seed(),
        tool_name="DraftArticle",
        system_prompt="系统提示",
        run_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        node_name="generate_draft",
        emit_paragraph=_emit,
    )
    assert len(emitted) == 3
    assert [p["paragraph_id"] for p in emitted] == ["p1", "p2", "p3"]


@pytest.mark.asyncio
async def test_emit_paragraph_event_noop_without_event_store() -> None:
    """event_store=None (deterministic / 测试路径) 时 emit_paragraph_event
    安全 no-op,不抛异常。"""
    from types import SimpleNamespace

    from app.infrastructure.langgraph.nodes._state import emit_paragraph_event

    ctx = SimpleNamespace(event_store=None)
    await emit_paragraph_event(
        ctx,
        task_id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        paragraph={"paragraph_id": "p1", "ordinal": 1, "content_md": "测试"},
    )


@pytest.mark.asyncio
async def test_emit_paragraph_event_publishes_paragraph_streamed(monkeypatch) -> None:
    """有 event_store 时发布 PARAGRAPH_STREAMED,payload 契约 = paragraph_id/
    ordinal/content_md,run_id 在信封顶层 (D5/D6)。"""
    from types import SimpleNamespace

    from app.infrastructure.langgraph.nodes._state import emit_paragraph_event

    captured: dict = {}

    async def _fake_publish(envelope, *, event_store):
        captured["type"] = envelope.type
        captured["payload"] = dict(envelope.payload)
        captured["task_id"] = envelope.task_id
        captured["run_id"] = envelope.run_id

    monkeypatch.setattr(
        "app.infrastructure.events.publish.publish_task_event", _fake_publish
    )

    tid, rid = uuid.uuid4(), uuid.uuid4()
    ctx = SimpleNamespace(event_store=object())  # 非 None → 走发布路径
    await emit_paragraph_event(
        ctx,
        task_id=tid,
        run_id=rid,
        paragraph={"paragraph_id": "p2", "ordinal": 2, "content_md": "正文"},
    )
    assert captured["type"] == "PARAGRAPH_STREAMED"
    assert captured["payload"] == {"paragraph_id": "p2", "ordinal": 2, "content_md": "正文"}
    assert captured["task_id"] == str(tid)
    assert captured["run_id"] == str(rid)


__all__ = []
