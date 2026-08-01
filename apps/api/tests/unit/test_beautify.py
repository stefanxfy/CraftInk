"""Phase 4 美化层测试 — _apply_annotations (文本包裹) + BeautifyAnnotator.

annotator 用 monkeypatch 替 invoke_structured (不调真 LLM)。
"""
from __future__ import annotations

import pytest

from app.adapters.publishing.render.beautify_annotator import (
    BeautifyAnnotations,
    BeautifyAnnotator,
)
from app.adapters.publishing.render.theme_renderer import render_markdown_to_wechat_html


# ---------- _apply_annotations (theme_renderer 消费标注) ----------


def test_apply_wraps_keyword_with_underline_span():
    md = "这是一个重要的核心观点, 值得标记。"
    html = render_markdown_to_wechat_html(
        md, "moyu-green", annotations={"keywords": ["核心观点"]}
    )
    assert "<span" in html
    assert "核心观点" in html
    assert "border-bottom" in html  # 下划线样式


def test_apply_skips_keywords_inside_code():
    # 正文有裸 keyword (包), 行内 code + 代码块内的 keyword 不包
    md = "正文核心观点处, 然后 `代码` 内。\n\n```\ncode\n```\n"
    html = render_markdown_to_wechat_html(
        md, "moyu-green", annotations={"keywords": ["核心观点"]}
    )
    # 只有正文 (不在 code) 的 keyword 被包 → 恰 1 个下划线 span
    assert html.count("<span") == 1


def test_apply_no_keywords_leaves_html_clean():
    md = "普通正文, 无标注。"
    html = render_markdown_to_wechat_html(md, "moyu-green", annotations={"keywords": []})
    assert "<span" not in html  # 无下划线 span


def test_apply_long_keyword_takes_priority_over_short():
    # "核心观点" 和 "核心" 都在: 长的优先, 不重复包
    md = "核心观点很重要。"
    html = render_markdown_to_wechat_html(
        md, "moyu-green", annotations={"keywords": ["核心观点", "核心"]}
    )
    # 长短语优先匹配 → 1 个 span ("核心观点"), "核心" 不再单独包
    assert html.count("<span") == 1
    assert "核心观点" in html


# ---------- BeautifyAnnotator ----------


async def test_annotator_returns_keywords_dict(monkeypatch):
    async def fake_invoke(provider, schema, messages, **kw):
        return BeautifyAnnotations(keywords=["短语A", "短语B"]), None

    monkeypatch.setattr(
        "app.adapters.publishing.render.beautify_annotator.invoke_structured",
        fake_invoke,
    )
    ann = BeautifyAnnotator(chat_model=object())
    result = await ann.annotate("# 标题\n正文 短语A 内容")
    assert result == {"keywords": ["短语A", "短语B"]}


# ---------- BeautifyHandler command ----------


class _FakeJobRepo:
    def __init__(self):
        self.store: dict = {}

    async def get(self, jid):
        return self.store.get(jid)

    async def update(self, j):
        self.store[j.id] = j


async def test_beautify_handler_enqueues_only_when_awaiting(monkeypatch):
    import uuid as _uuid

    from app.application.commands.publish import BeautifyCommand, BeautifyHandler
    from app.domain.publishing.publish_job import PublishJob
    from app.domain.shared.errors import IllegalStateTransition

    sent: list = []
    monkeypatch.setattr(
        "app.infrastructure.celery.app.celery_app.send_task",
        lambda name, args=None, **kw: sent.append((name, args)),
    )

    # AWAITING_CONFIRM → 触发 celery
    job = PublishJob(article_version_id=_uuid.uuid4(), task_id=_uuid.uuid4())
    job.mark_awaiting_confirm(preview_html="<p>x</p>", prepared_markdown="md")
    repo = _FakeJobRepo()
    repo.store[job.id] = job
    await BeautifyHandler(job_repo=repo).execute(BeautifyCommand(job_id=job.id))
    assert sent and sent[0][0] == "app.worker.tasks.publish.beautify_publish_run"

    # RENDERING → 拒绝
    sent.clear()
    job2 = PublishJob(article_version_id=_uuid.uuid4(), task_id=_uuid.uuid4())
    repo2 = _FakeJobRepo()
    repo2.store[job2.id] = job2
    with pytest.raises(IllegalStateTransition):
        await BeautifyHandler(job_repo=repo2).execute(BeautifyCommand(job_id=job2.id))
    assert sent == []
