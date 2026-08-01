"""build_system_message parts 顺序（优化点 1：稳定层前置换缓存命中）。

断言：
- 稳定层（写作风格 / 创作指引 / KB 边界）出现在差异层（task_memory / 角色行 /
  输出方式）之前——这是让不同角色共享缓存前缀的关键；
- drafter / rewriter 共享同一稳定前缀（角色行才是分歧点）；
- reflector 不注入 task_memory、自评维度在角色行之后；
- paragraph_mode 与 task_memory 同组（在 role_line 之前，延长 drafter↔rewriter
  二次前缀）；
- 输出方式始终最后（recency 强化 tool_call）。
"""
from __future__ import annotations

import pytest

from app.infrastructure.langgraph.nodes import _state
from app.infrastructure.langgraph.nodes._state import (
    K_PARAGRAPH_MODE,
    K_STYLE_DESCRIPTION,
    K_TASK_MEMORY,
    K_WEB_SEARCH_ENABLED,
    K_WRITING_GUIDANCE,
    build_system_message,
    role_for_drafter,
    role_for_reflector,
    role_for_rewriter,
)

_STUB = {
    "prompt.actor.role_line.drafter": "[角色行·撰稿人]",
    "prompt.actor.role_line.reflector": "[角色行·评审人]",
    "prompt.actor.role_line.rewriter": "[角色行·改写人]",
    "prompt.actor.format.rubric": "[自评维度]",
    "prompt.actor.format.paragraph_mode": "[分段生成提示]",
}


@pytest.fixture(autouse=True)
def stub_prompt_cache(monkeypatch):
    """让 build_system_message 不依赖 DB（prompt_cache miss → 固定文案）。"""
    monkeypatch.setattr(_state.prompt_cache, "get", lambda key, *a, **k: _STUB.get(key, ""))


def _state_dict(**over):
    base = {
        K_STYLE_DESCRIPTION: "【风格描述正文】",
        K_WRITING_GUIDANCE: "【创作指引起正文】",
        K_TASK_MEMORY: "【任务记忆正文】",
        K_PARAGRAPH_MODE: False,
        K_WEB_SEARCH_ENABLED: False,
    }
    base.update(over)
    return base


def test_stable_layer_precedes_difference_layer_for_drafter():
    s = build_system_message(_state_dict(), role_for_drafter())
    i_style = s.index("写作风格要求")
    i_guide = s.index("创作指引")
    i_kb = s.index("系统级原则——引用材料约定")
    i_mem = s.index("【任务记忆正文】")
    i_role = s.index("[角色行·撰稿人]")
    i_out = s.index("输出方式：调用 DraftArticle")
    assert i_style < i_guide < i_kb < i_mem < i_role < i_out
    # 输出方式是最后一段（recency 强化 tool_call）
    assert s.rstrip().endswith("结构化工具产出结果。")


def test_drafter_and_rewriter_share_stable_prefix():
    sd = build_system_message(_state_dict(), role_for_drafter())
    sr = build_system_message(_state_dict(), role_for_rewriter())
    kb = "系统级原则——引用材料约定"
    # KB 边界及之前的稳定层在两个角色里逐字一致（共享缓存前缀）
    prefix_len = sd.index(kb) + len(kb)
    assert sd[:prefix_len] == sr[:prefix_len]
    # 角色行是分歧点（在稳定层之后才出现）
    assert "[角色行·撰稿人]" in sd
    assert "[角色行·改写人]" in sr


def test_reflector_omits_task_memory_and_rubric_after_role():
    s = build_system_message(_state_dict(), role_for_reflector())
    assert "【任务记忆正文】" not in s  # reflector 不注入 task_memory（保自评客观）
    assert s.index("[角色行·评审人]") < s.index("[自评维度]")  # rubric 在 role 之后
    assert s.rstrip().endswith("结构化工具产出结果。")  # 输出方式最后


def test_paragraph_mode_precedes_role_line():
    s = build_system_message(_state_dict(**{K_PARAGRAPH_MODE: True}), role_for_rewriter())
    # paragraph_mode 与 task_memory/rework 同组，在 role_line 之前（延长 drafter↔rewriter 二次前缀）
    assert s.index("[分段生成提示]") < s.index("[角色行·改写人]")
