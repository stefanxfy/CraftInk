"""Deterministic ``BaseChatModel`` stand-in (US5 / Step 7).

``DeterministicChatModel`` is the langchain-native stand-in the refactored
graph consumes: emits ``AIMessage`` tool-calls matching the bound schema
(``DraftArticle`` / ``CritiqueDraft`` / ``RewriteArticle``) so the reflection
graph runs unchanged in tests / offline / no-configured-key mode.

Payload shapes match what the real provider must produce
(``app.infrastructure.langgraph.schemas``): paragraph_ids ``p1/p2/p3``,
``ai_score=78``, ``retrieval_queries`` defaulted to ``[]``. ``usage_metadata``
is synthesised so FR-020 token tracking has non-zero numbers even in
deterministic mode.

Note: per-paragraph chunk citations were removed in phase 2. Article-level
tracking (``selected_material_ids``) lives on the TaskRun, so the deterministic
payload no longer carries ``citations`` keys.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from langchain_core.language_models import BaseChatModel


# Roughly-approximate token count: 1 token ≈ 4 chars (English/Chinese mix).
def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


_TOPIC_RE = re.compile(r"(?:topic|主题|subject)\s*[:：]\s*(.+)", re.IGNORECASE | re.DOTALL)

# 分段模式下回传上下文里的已写段数标记 (见 _react_paragraphs._render_so_far)。
_WRITTEN_COUNT_RE = re.compile(r'<written_paragraphs count="(\d+)"')


def _written_count(prompt: str) -> int:
    """分段模式: 从回传上下文解析已写段数 (deterministic 无状态,靠此计数)。"""
    m = _WRITTEN_COUNT_RE.search(prompt)
    return int(m.group(1)) if m else 0


def _detect_mode(prompt: str) -> str:
    p = prompt.lower()
    if "rewrite" in p:
        return "rewrite"
    if "reflect" in p or "反思" in p or "review" in p and "reviewer" not in p:
        return "reflect"
    if "draft" in p or "generate" in p or "起草" in p:
        return "draft"
    return "draft"


def _extract_topic(prompt: str) -> str:
    m = _TOPIC_RE.search(prompt)
    if m:
        return m.group(1).strip().splitlines()[0][:200]
    # Fallback: first non-empty line truncated.
    for line in prompt.splitlines():
        line = line.strip()
        if line:
            return line[:200]
    return "未命名主题"


# =====================================================================
# Payload builders (module-level so both stand-in classes share them)
# =====================================================================


def _draft_body(topic: str) -> dict[str, Any]:
    """Three paragraphs with stable IDs p1/p2/p3 — the deterministic mirror
    of a real LLM's first-pass draft. Article-level chunk usage is recorded
    on the TaskRun via ``selected_material_ids``; per-paragraph citation
    fields were dropped in phase 2."""
    return {
        "paragraphs": [
            {
                "paragraph_id": "p1",
                "ordinal": 1,
                "content_md": (
                    f"## 引言\n本文围绕「{topic}」展开讨论。"
                    f"首先回顾相关背景,并据此提出本文的核心论点。"
                ),
            },
            {
                "paragraph_id": "p2",
                "ordinal": 2,
                "content_md": (
                    f"## 主体\n在此基础上,本文进一步论证。"
                    f"考虑到不同的应用场景与限制条件,讨论逐层展开。"
                ),
            },
            {
                "paragraph_id": "p3",
                "ordinal": 3,
                "content_md": f"## 结论\n综上,「{topic}」的研究仍有继续深挖的价值。",
            },
        ]
    }


def _reflect_body(topic: str) -> dict[str, Any]:
    return {
        "issues": [
            f"主体段(p2)论述展开不够,缺乏具体例证支持「{topic}」的论点。",
            "结论段(p3)与前文呼应较弱,建议增加回扣。",
        ],
        "suggestions": [
            "为 p2 补充一至两个具体例子。",
            "在 p3 开头明确回扣 p1 的核心论点。",
        ],
        "rewrite_summary": f"在 p2 增加「{topic}」相关的具体例证,并在 p3 强化与引言的回扣。",
        "ai_score": 78,
        "needs_optimization": True,
        "reflection_summary": "整体结构清晰,但主体段需要更具体的支撑材料。",
    }


def _rewrite_body(topic: str) -> dict[str, Any]:
    """Preserve paragraph_ids p1/p2/p3 (FR-011). Content is rewritten
    deterministically based on the topic so the graph sees fresh
    paragraphs with the same anchors. Citation fields dropped in phase 2."""
    return {
        "paragraphs": [
            {
                "paragraph_id": "p1",
                "ordinal": 1,
                "content_md": (
                    f"## 引言(修订)\n本文以「{topic}」为研究对象。"
                    f"基于既有文献,本文提出新的分析框架。"
                ),
            },
            {
                "paragraph_id": "p2",
                "ordinal": 2,
                "content_md": (
                    f"## 主体(修订)\n以「{topic}」的两个具体案例说明:其一,..."
                    f"其二,... 通过对照分析,论证本文的核心观点。"
                ),
            },
            {
                "paragraph_id": "p3",
                "ordinal": 3,
                "content_md": (
                    f"## 结论(修订)\n回到本文开篇的核心论点,"
                    f"「{topic}」的研究不仅在理论上回应了既有讨论,"
                    f"也在实践中具有进一步探索的空间。"
                ),
            },
        ]
    }


def _write_next_paragraph_body(topic: str, written_count: int) -> dict[str, Any]:
    """分段模式单段 payload。``written_count`` = 已写段数,本次写第
    ``written_count+1`` 段。复用 ``_draft_body`` 的 p1/p2/p3 三段,写到
    最后一段 (p3) 时 ``is_finished=true`` 终止循环。"""
    bodies = _draft_body(topic)["paragraphs"]
    i = min(written_count, len(bodies) - 1)
    return {
        "reasoning": f"撰写第 {i + 1} 段",
        "paragraph": bodies[i],
        "is_finished": i >= len(bodies) - 1,
    }


def _diagnose_body(prompt: str, style_name: str) -> dict[str, Any]:
    """Self-evolving-style diagnosis stand-in.

    The stand-in flips ``root_cause`` by scanning the rework evidence in the
    prompt: mentions of factual / data issues → NON_STYLE (don't touch the
    style); otherwise STYLE with a candidate description. Lets the diagnose
    handler tests cover BOTH paths without a real LLM, mirroring how the
    reflection stand-in returns a fixed ``CritiqueDraft``.
    """
    if any(k in prompt for k in ("事实", "数据", "factual", "编造", "引用错误")):
        return {
            "root_cause": "NON_STYLE",
            "diagnosis_report": (
                f"根因为事实/数据问题，与「{style_name}」风格描述无关，"
                "建议核查素材与引用而非改动风格。"
            ),
            "proposed_description": None,
        }
    return {
        "root_cause": "STYLE",
        "diagnosis_report": (
            f"当前「{style_name}」风格描述缺少对语气/专业度的明确约束，"
            "导致正文偏随意。"
        ),
        "proposed_description": (
            f"## 优化后的「{style_name}」风格描述\n"
            "语气：严谨克制，避免口语化表达与情绪化用词；"
            "句式：长短句交替，论述段落以完整论证收尾；"
            "用词：专业术语首次出现需释义。"
        ),
    }


# =====================================================================
# langchain BaseChatModel stand-in (consumed by the refactored graph)
# =====================================================================


class DeterministicChatModel(BaseChatModel):
    """langchain ``BaseChatModel`` stand-in (offline / tests / no configured key).

    The refactored graph nodes consume the model via ``bind_tools`` +
    ``PydanticToolsParser``, so the stand-in emits an ``AIMessage`` whose
    ``tool_calls`` match the bound schema (``DraftArticle`` /
    ``CritiqueDraft`` / ``RewriteArticle`` from
    ``app.infrastructure.langgraph.schemas``).

    Mode is decided from the *bound tool's class name* (each node binds exactly
    one schema), with the prompt-derived ``topic`` feeding the templated
    content. ``usage_metadata`` is synthesised so FR-020 token tracking has
    non-zero numbers even in deterministic mode.
    """

    model_name: str = "deterministic-v1"

    def bind_tools(self, tools, **kwargs):  # type: ignore[override]
        # Stash the raw pydantic schema classes so ``_generate`` can read the
        # requested tool name. ``self.bind`` flows them through as ``tools=``
        # kwarg into ``_generate``.
        return self.bind(tools=tools, **kwargs)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.messages import AIMessage
        from langchain_core.outputs import ChatGeneration, ChatResult

        schema_name = self._first_tool_name(kwargs.get("tools") or [])
        prompt = self._render_prompt(messages)
        topic = _extract_topic(prompt)
        mode = self._mode_for(schema_name)
        if mode == "reflect":
            payload: dict[str, Any] = _reflect_body(topic)
        elif mode == "rewrite":
            payload = _rewrite_body(topic)
        elif mode == "write_next_paragraph":
            # 分段模式: 已写段数从 prompt 里的 <written_paragraphs count="N">
            # 标记解析 (deterministic 无状态,靠回传上下文计数)。
            payload = _write_next_paragraph_body(topic, _written_count(prompt))
        elif mode == "diagnose":
            # Scan ONLY the user content for root-cause keywords. The system
            # prompt (registry default) itself contains "事实" as part of the
            # NON_STYLE definition — scanning the full prompt would always
            # flip the verdict to NON_STYLE. topic (≈ style name) feeds the
            # templated report/candidate text.
            user_text = "\n".join(
                str(getattr(m, "content", "") or "")
                for m in messages
                if type(m).__name__ == "HumanMessage"
            )
            payload = _diagnose_body(user_text, topic)
        else:
            payload = _draft_body(topic)
        # Schemas require retrieval_queries; keep the payload conformant even
        # though the deterministic stand-in never asks for extra retrieval.
        payload.setdefault("retrieval_queries", [])

        tool_name = schema_name or "DraftArticle"
        call_id = "call_" + hashlib.sha1(f"{tool_name}:{topic}".encode()).hexdigest()[:16]
        prompt_tokens = _approx_tokens(prompt)
        completion_tokens = _approx_tokens(json.dumps(payload, ensure_ascii=False))
        ai = AIMessage(
            content="",
            tool_calls=[{"name": tool_name, "args": payload, "id": call_id}],
            usage_metadata={
                "input_tokens": prompt_tokens,
                "output_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        )
        return ChatResult(generations=[ChatGeneration(message=ai)])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        # Pure-Python, no I/O — skip the default thread-pool dispatch.
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)

    @staticmethod
    def _first_tool_name(tools: list[Any]) -> str | None:
        for t in tools:
            name = getattr(t, "__name__", None) or getattr(t, "name", None)
            if name:
                return str(name)
        return None

    @staticmethod
    def _mode_for(schema_name: str | None) -> str:
        if schema_name == "CritiqueDraft":
            return "reflect"
        if schema_name == "RewriteArticle":
            return "rewrite"
        if schema_name == "WriteNextParagraph":
            return "write_next_paragraph"
        if schema_name == "DiagnoseStyle":
            return "diagnose"
        return "draft"

    @staticmethod
    def _render_prompt(messages) -> str:
        return "\n".join(str(getattr(m, "content", "") or "") for m in messages)

    @property
    def _llm_type(self) -> str:
        return "deterministic"


__all__ = ["DeterministicChatModel"]