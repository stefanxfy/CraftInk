"""Unit tests for ``ArticleParagraph.content_md`` field type contract.

``content_md`` is now typed as ``MarkdownContent`` (an ``Annotated[str]``
alias in ``app.infrastructure.langgraph.schemas``). This module pins the
load-bearing change that addresses the 2026-07-22 18:01:47
``DraftArticle`` ``content_md`` dict-vs-str failure:

  * ``content_md`` remains a ``str`` at runtime (zero serialization impact
    for valid Markdown).
  * ``min_length=1`` rejects empty strings — a regression guard against
    the LLM emitting ``""`` to "skip" a paragraph.
  * The schema's ``description`` (in JSON Schema) explicitly forbids
    nested objects / arrays / control tokens from being embedded in
    this field; the in-loop retry feedback piggybacks on this so the
    model sees a consistent message.
  * **No** HTML-tag blacklist is added — legitimate Markdown commonly
    contains ``<`` and ``>`` (code spans, table comparison, HTML inline
    in CommonMark), so an HTML validator would create a new class of
    false rejections. The dict-vs-str guard is sufficient for the
    known failure mode.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.infrastructure.langgraph.schemas import ArticleParagraph


def _paragraph(content_md: str) -> ArticleParagraph:
    return ArticleParagraph(paragraph_id="p1", ordinal=1, content_md=content_md)


def test_content_md_accepts_valid_markdown() -> None:
    """Common Markdown patterns must continue to pass — the contract is
    a superset of the prior ``str`` default. Validates that the new
    ``min_length=1`` and ``description`` change did NOT accidentally
    tighten the schema against legitimate drafts."""
    samples = [
        "# 标题\n\n正文。",
        "## 二级标题\n\n- 列表项 1\n- 列表项 2",
        "**加粗** 与 *斜体*。",
        "段落。\n\n第二段。",
        "```python\nprint('hi')\n```",
    ]
    for s in samples:
        p = _paragraph(s)
        assert p.content_md == s
        assert isinstance(p.content_md, str)


def test_content_md_rejects_empty_string() -> None:
    """Empty string is now invalid (``min_length=1``). Regression for the
    silent-skip failure mode where the LLM emitted ``""`` for a
    paragraph instead of writing real content."""
    with pytest.raises(PydanticValidationError) as exc_info:
        _paragraph("")
    # Verify the failure is on content_md specifically.
    errors = exc_info.value.errors()
    assert any(
        e["loc"] == ("content_md",) for e in errors
    ), f"content_md must be the failing field; got {errors!r}"


def test_content_md_accepts_angles_in_code_spans_and_tables() -> None:
    """``<`` and ``>`` in legitimate Markdown (code spans, comparison
    operators, table separators) must pass. This is the explicit reason
    the schema does NOT add an HTML-tag blacklist — Markdown permits
    these characters widely, and a blacklist would create a new class
    of false rejections worse than the bug it tries to prevent.
    """
    samples = [
        "代码段：`a < b and c > d`",
        "比较：1 < 2 > 0",
        "```python\nif x < 10 and y > 0: pass\n```",
        "_SATISFIED_MARKER = \"<<NO_REVISIONS_NEEDED>>\"",
        "模板：{% if x < 5 %}body{% endif %}",
        "HTML 行内：<kbd>Ctrl</kbd> + <kbd>C</kbd> 复制",
    ]
    for s in samples:
        # Must NOT raise — this is the load-bearing assertion.
        p = _paragraph(s)
        assert p.content_md == s


def test_content_md_runtime_type_remains_str() -> None:
    """The new ``MarkdownContent`` alias is purely an annotation — at
    runtime ``content_md`` is still ``str``. This guards the persistence
    path (``persist_article_version``) and any API serialization that
    depends on the field being a plain string."""
    p = ArticleParagraph(paragraph_id="p1", ordinal=1, content_md="正文。")
    assert type(p.content_md) is str
    # And model_dump returns a string, not an Annotated metadata object.
    dumped = p.model_dump()
    assert dumped["content_md"] == "正文。"
    assert type(dumped["content_md"]) is str


# -------- 章节标题自然语言禁令（heading-prefix ban）——
# 回归 for 2026-07-22 14:02:18 LLM 把 `## p3 · …` 当章节标题写入
# content_md 的事件。schema description 必须把禁令传达给工具调用层。


def test_content_md_description_bans_p_prefixed_headings() -> None:
    """`ArticleParagraph.content_md` 的 description 必须显式禁止把
    paragraph_id 当标题前缀，包括 ## 一级与 ### / #### 子标题层级。
    这条 line 是 schema description 的 "锚点契约"：当 LLM 走
    PydanticToolsParser 时，description 进入 JSON Schema 的 description
    字段，与 role 行 prompt 一起形成双层防护。"""
    desc = ArticleParagraph.model_fields["content_md"].description
    assert isinstance(desc, str)
    # 一级（##）禁令。
    assert "## p<n>" in desc or "## p" in desc, (
        f"一级标题禁令字面必须出现 (expected `## p<n>` / `## p3` 等); got: {desc!r}"
    )
    # 子标题（### / ####）禁令。
    assert "### p<n>" in desc or "### p" in desc, (
        f"子标题禁令字面必须出现 (expected `### p<n>` / `### p3.1`); got: {desc!r}"
    )
    assert "####" in desc, (
        f"#### 必须被提及 (不止覆盖到 ###); got: {desc!r}"
    )
    # 自然语言宣言。
    assert "自然语言" in desc, (
        f"description 必须告诉模型标题用自然语言; got: {desc!r}"
    )


def test_markdowncontent_alias_description_matches_field_description() -> None:
    """MarkdownContent Annotated alias 的 description 与 ArticleParagraph.
    content_md 字段的 description 同步。这条是 "两条 description 永远
    不能漂移" 的不变式 — 防止有人改了 alias 忘了改字段，反之亦然。"""
    from typing import get_type_hints, get_args
    from app.infrastructure.langgraph.schemas import MarkdownContent

    field_desc = ArticleParagraph.model_fields["content_md"].description
    # MarkdownContent = Annotated[str, Field(min_length=1, description=...)]
    args = get_args(MarkdownContent)
    # The Annotated metadata carries the Field with description.
    alias_desc = None
    for a in args:
        if hasattr(a, "description"):
            alias_desc = a.description
            break
    # The alias may either carry a Field directly (Python 3.13 / pydantic v2)
    # or its description may live on the Field attached to a metadata entry.
    # Look one level deeper if not found.
    if alias_desc is None:
        for a in args:
            for sub in getattr(a, "__metadata__", ()):
                if hasattr(sub, "description"):
                    alias_desc = sub.description
                    break
            if alias_desc:
                break
    assert alias_desc is not None, "MarkdownContent alias must carry a description"
    assert alias_desc == field_desc, (
        "MarkdownContent alias description MUST equal field description"
    )