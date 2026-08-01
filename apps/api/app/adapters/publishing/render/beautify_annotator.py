"""LLM 美化标注 (Phase 4 ②层) — MD → 主题无关内容标注 (关键词下划线).

产出**主题无关**的标注 (哪些核心短语要下划线), 由 ``theme_renderer`` 消费
(套主题的下划线样式)。切主题只重跑主题渲染 (①层), 标注复用 (design §4.2 两
层解耦; Q3 决议: 美化跑一次, 不随主题重跑)。

仿 ``DiagnoseStyleHandler``: ``invoke_structured`` + Pydantic schema。
"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import HumanMessage
from pydantic import BaseModel, Field

from app.adapters.llm.reasoning import ProviderAdapter
from app.infrastructure.langgraph.nodes._actor import invoke_structured


class BeautifyAnnotations(BaseModel):
    """LLM 产出的主题无关标注: 全文核心短语 (下划线标记用)."""

    keywords: list[str] = Field(
        default_factory=list,
        description=(
            "全文最重要的 5-15 个短语 (4-15 字), 用于下划线标记。"
            "优先核心观点/结论/关键数据/专有名词; 必须是文章原文里能直接找到的片段。"
        ),
    )


_SYSTEM_PROMPT = """你是公众号排版助手。读完文章, 选出 5-15 个最值得用下划线标记的核心短语。

规则:
- 优先: 核心观点、结论、关键数据、专有名词。
- 每个短语 4-15 字, 必须是文章原文里**原样出现**的片段 (能直接 find 到)。
- 全文 5-15 个, 不贪多 (最强锚点 ≤5 的精神)。
- 不要改写、不要总结、不要生造。"""


def _user_prompt(markdown: str) -> str:
    # 截断超长 (避免 token 爆; 下划线标记前 ~8k 字足够)
    body = markdown[:8000]
    return f"从下面文章选出 5-15 个核心短语 (原文片段):\n\n{body}"


class BeautifyAnnotator:
    """MD → 主题无关标注 ({keywords: [...]})."""

    __slots__ = ("_chat_model", "_adapter")

    def __init__(self, chat_model: Any, adapter: ProviderAdapter | None = None) -> None:
        self._chat_model = chat_model
        self._adapter = adapter

    async def annotate(self, markdown: str) -> dict[str, Any]:
        """MD → 标注 dict (供 PublishJob.beautify_annotations 存)。"""
        parsed, _ai = await invoke_structured(
            self._chat_model,
            BeautifyAnnotations,
            [HumanMessage(content=_user_prompt(markdown))],
            tool_name="BeautifyAnnotations",
            system_prompt=_SYSTEM_PROMPT,
            node_name="beautify_publish",
            adapter=self._adapter,
        )
        assert isinstance(parsed, BeautifyAnnotations)
        return {"keywords": list(parsed.keywords)}
