"""Structured-output schemas for the reflection graph (US5 refactor).

These pydantic models are bound to the chat model via ``bind_tools`` so the
LLM emits structured tool-calls instead of free-form JSON we have to parse
defensively. This replaces the legacy ``response_format={"type":"json_object"}``
+ ``json.loads`` path that broke on GLM thinking-mode (``reasoning_content``
ate the JSON and ``message.content`` came back truncated → ``ai_score=None``).

Each schema is a *tool* the actor calls:

  - ``DraftArticle``     → generate_draft node (first article version)
  - ``CritiqueDraft``    → reflect node (self-eval; mirrors the FR-013
                           allowlist in ``redaction.py``)
  - ``RewriteArticle``   → rewrite node (revised version)

All three carry an optional ``retrieval_queries`` field. When non-empty the
graph routes through the ``execute_tools`` ToolNode (reflexion pattern) so
the next actor sees fresh retrieved/web context in the messages channel.

Field shapes mirror the deterministic provider's JSON contract
(``app/adapters/llm/deterministic.py``) and the persistence contract
(``_persist.persist_article_version``): paragraph_id is a stable string.
Article-level citation tracking (which ``selected_material_ids`` were used)
lives on the TaskRun, not on individual paragraphs — phase-2 cleanup
removed per-paragraph chunk citations.
"""
from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

from app.infrastructure.prompts.cache import schema_description


# ---------------------------------------------------------------------
# Shared types
# ---------------------------------------------------------------------

#: ``MarkdownContent`` 强化了 ``content_md`` 的类型契约。
#: 它仍是运行时 ``str``，但通过 ``min_length=1`` 拒绝空字符串，并通过
#: description 提示模型：必须是纯字符串，禁止把 JSON object / array / 嵌套结构
#: 或来源材料中的控制 token 嵌入此字段。description 会被传给 LLM（pydantic 把它
#: 序列化进 JSON Schema 喂给工具描述），从而在重试回路中成为字段路径级指令的
#: 语义依据。本计划有意 **不** 在此加 HTML 标签黑名单，因为合法 Markdown 中
#: 常出现 ``<`` / ``>``，会误伤；本次根因是 dict-vs-str，不是 HTML 泄漏。
MarkdownContent = Annotated[
    str,
    Field(
        min_length=1,
        description=schema_description("prompt.schema.markdown_content.description"),
    )
]


# ---------------------------------------------------------------------
# Nested shapes — shared by DraftArticle / RewriteArticle
# ---------------------------------------------------------------------


class ArticleParagraph(BaseModel):
    """One paragraph of the article. ``paragraph_id`` is a STABLE string
    anchor (e.g. p1/p2/p3) — the rewrite MUST preserve the same ids so
    versions stay comparable across revisions."""

    paragraph_id: str = Field(description="稳定段落锚点字符串,如 p1/p2/p3,改写时不可变")
    ordinal: int = Field(default=1, ge=1, description="段落顺序,从 1 起")
    content_md: MarkdownContent = Field(
        description=schema_description("prompt.schema.markdown_content.description"),
    )


# ---------------------------------------------------------------------
# Actor tools
# ---------------------------------------------------------------------


class DraftArticle(BaseModel):
    """生成文章首版草稿。每段必须带稳定 paragraph_id。"""

    paragraphs: list[ArticleParagraph] = Field(
        description="文章段落列表,每段带 paragraph_id/ordinal/content_md"
    )
    retrieval_queries: list[str] = Field(
        default_factory=list,
        description="若需补充资料(知识库或联网搜索),可在此提出查询词(可空);联网检索开启时此处作为联网搜索词",
    )


class CritiqueDraft(BaseModel):
    """对当前草稿做自我评估,给出问题、改进建议与 0-100 分。

    分数维度对应人工审核的三维(事实性 / 风格匹配 / 可读性)。
    ai_score 是综合参考分;**是否继续反思改写由 needs_optimization 决定**
    (ai_score 不再作为终止判据)。
    """

    issues: list[str] = Field(
        default_factory=list,
        description="草稿存在的关键问题(事实性/结构/风格/可读性)",
    )
    suggestions: list[str] = Field(
        default_factory=list,
        description="针对问题的具体改进建议",
    )
    rewrite_summary: str = Field(
        default="",
        description="若要改写,一句话说明本轮改写重点",
    )
    ai_score: int = Field(
        ge=0,
        le=100,
        description="综合自评得分 0-100(事实性+风格匹配+可读性),仅作参考分",
    )
    needs_optimization: bool = Field(
        description=(
            "当前草稿是否仍需进一步优化改写。true=仍有实质改进空间,需继续反思改写;"
            "false=已达可交付质量,可停止反思进入审核。注意:ai_score 仅作参考分,"
            "真正决定是否继续反思的是本字段。"
        ),
    )
    reflection_summary: str = Field(
        default="",
        description="本轮反省小结,供审核者参考(不含模型内部推理原文)",
    )
    retrieval_queries: list[str] = Field(
        default_factory=list,
        description="若反省发现知识缺口,可在此提出补充检索查询(可空);联网检索开启时此处作为联网搜索词",
    )


class RewriteArticle(BaseModel):
    """按反省建议改写文章,产出新版本。必须沿用上一版的 paragraph_id。"""

    paragraphs: list[ArticleParagraph] = Field(
        description="改写后的段落列表,paragraph_id 必须与上一版一致"
    )
    retrieval_queries: list[str] = Field(
        default_factory=list,
        description="若需补充资料(知识库或联网搜索),可在此提出查询词(可空);联网检索开启时此处作为联网搜索词",
    )


class WriteNextParagraph(BaseModel):
    """ReAct 分段生成:每次只写文章的一个段落(paragraph_mode=True)。

    draft/rewrite 节点在分段模式下循环调用本工具:每次产出一段,已写段落
    作为上下文回传保证衔接,``is_finished`` 终止循环。聚合后的全部段落拼成
    一个完整 ArticleVersion 给 reflect 评审,与一次性 DraftArticle/RewriteArticle
    路径对下游完全透明。
    """

    reasoning: str = Field(
        default="",
        description="本轮要写的段落构思:承接上文、本段重点(可选,ReAct 的 Thought)",
    )
    paragraph: ArticleParagraph = Field(
        description="本段正文。paragraph_id 按 p1/p2/p3 顺序;rewrite 须与上一版对应段一致",
    )
    is_finished: bool = Field(
        default=False,
        description="本段写完后全文是否已完整。最后一段置 true 终止循环;中间段保持 false",
    )
    retrieval_queries: list[str] = Field(
        default_factory=list,
        description="若需补充资料(知识库或联网搜索),可在此提出查询词(可空)",
    )


__all__ = [
    "ArticleParagraph",
    "DraftArticle",
    "CritiqueDraft",
    "RewriteArticle",
    "WriteNextParagraph",
]