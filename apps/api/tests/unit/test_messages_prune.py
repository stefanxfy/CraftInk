"""prune_old_article_bodies 单测（优化点 4：历史版本正文裁剪）。

纯函数，不依赖 state/DB。验证：
- 旧版本 Draft/Rewrite 整对删（AIMessage + 配对 ToolMessage）；
- 最新版本正文 + 全部 critique 保留；
- tool_call / tool_call_id 配对完整（OpenAI 协议）；
- 版本数 ≤ keep_last 时 no-op。
"""
from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.infrastructure.langgraph.nodes._messages_prune import prune_old_article_bodies


def _ai(name: str, tc_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": {}, "id": tc_id}])


def _tool(tc_id: str) -> ToolMessage:
    return ToolMessage(content="", tool_call_id=tc_id)


def _names(msgs):
    return [m.tool_calls[0]["name"] for m in msgs if isinstance(m, AIMessage)]


def test_drops_old_article_keeps_latest_and_all_critiques():
    msgs = [
        HumanMessage(content="<kb>素材</kb>"),
        _ai("DraftArticle", "d1"), _tool("d1"),
        _ai("CritiqueDraft", "c1"), _tool("c1"),
        _ai("RewriteArticle", "r1"), _tool("r1"),
        _ai("CritiqueDraft", "c2"), _tool("c2"),
    ]
    out = prune_old_article_bodies(msgs, keep_last=1)
    # 旧 Draft 删；最新 Rewrite 留；两个 Critique 全留
    assert _names(out) == ["CritiqueDraft", "RewriteArticle", "CritiqueDraft"]
    # 旧 Draft 的 ToolMessage 随对删除（成对）
    ids = {m.tool_call_id for m in out if isinstance(m, ToolMessage)}
    assert "d1" not in ids
    assert {"c1", "r1", "c2"} <= ids
    # kb 留
    assert any(isinstance(m, HumanMessage) for m in out)


def test_preserves_tool_call_tool_message_pairing():
    """裁剪后每个 AIMessage tool_call 仍有配对 ToolMessage（OpenAI 协议要求）。"""
    msgs = [
        HumanMessage(content="kb"),
        _ai("DraftArticle", "d1"), _tool("d1"),
        _ai("CritiqueDraft", "c1"), _tool("c1"),
        _ai("RewriteArticle", "r1"), _tool("r1"),
    ]
    out = prune_old_article_bodies(msgs, keep_last=1)
    tool_ids = {m.tool_call_id for m in out if isinstance(m, ToolMessage)}
    for m in out:
        if isinstance(m, AIMessage) and m.tool_calls:
            assert m.tool_calls[0]["id"] in tool_ids


def test_noop_when_fewer_versions_than_keep_last():
    """draft 首轮只有一版（无旧版本），prune 应 no-op。"""
    msgs = [HumanMessage(content="kb"), _ai("DraftArticle", "d1"), _tool("d1")]
    out = prune_old_article_bodies(msgs, keep_last=1)
    assert _names(out) == ["DraftArticle"]
    assert len(out) == len(msgs)  # 未裁剪


def test_keep_last_two_preserves_two_latest_articles():
    msgs = [
        HumanMessage(content="kb"),
        _ai("DraftArticle", "d1"), _tool("d1"),
        _ai("RewriteArticle", "r1"), _tool("r1"),
        _ai("RewriteArticle", "r2"), _tool("r2"),
    ]
    out = prune_old_article_bodies(msgs, keep_last=2)
    # 留最新两版（r1/r2），删最早的 Draft
    assert _names(out) == ["RewriteArticle", "RewriteArticle"]
    ids = {m.tool_call_id for m in out if isinstance(m, ToolMessage)}
    assert "d1" not in ids and {"r1", "r2"} <= ids


def test_empty_list_noop():
    assert prune_old_article_bodies([], keep_last=1) == []
