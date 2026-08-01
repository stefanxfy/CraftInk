"""Phase 2 渲染层测试 — theme_renderer / validators / mermaid.

全离线 (mermaid 用 monkeypatch 注入 fake mmdc / _render_one; 不依赖真实
mmdc + Chromium)。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.adapters.publishing.render.mermaid import render_mermaid_blocks
from app.adapters.publishing.render.theme_renderer import (
    list_themes,
    render_markdown_to_wechat_html,
)
from app.adapters.publishing.render.validators import validate_gzh_html


# ---------- theme_renderer ----------


def test_render_applies_inline_styles_and_strips_class():
    md = (
        "# 大标题\n\n"
        "正文段落 **加粗** 内容。\n\n"
        "> 引用块\n\n"
        "```\ncode line\n```\n\n"
        "- 列表项\n"
    )
    html = render_markdown_to_wechat_html(md, "moyu-green")
    assert 'style="' in html  # 内联样式已加
    assert "class=" not in html  # class 已剥
    assert "id=" not in html  # id 已剥
    assert "#059669" in html  # 摸鱼绿主色
    assert "<h1" in html and "<blockquote" in html and "<pre" in html and "<ul" in html


def test_render_pre_code_not_double_styled():
    # pre 内的 code 不加行内 code 样式 (用 pre 整体样式), 避免深底叠浅底
    md = "```\nx = 1\n```\n"
    html = render_markdown_to_wechat_html(md, "moyu-green")
    assert "<pre" in html and "code" in html
    # pre 内 code 不应有行内 code 的浅绿底样式 (#ecfdf5 是 code 的 background)
    pre_code = html[html.find("<pre") :]
    assert "#ecfdf5" not in pre_code


def test_render_unknown_theme_raises():
    with pytest.raises(ValueError):
        render_markdown_to_wechat_html("# x", "nonexistent")


# ---------- table boundary normalization (2026-08-01) ----------
#
# python-markdown's tables extension is "greedy": once it sees a
# ``|---|---|`` separator, every following non-blank line is absorbed
# into the table — including lines without ``|`` (they become a single-
# column row with the rest of the cells empty). ``_normalize_md`` must
# therefore insert a blank line BOTH before the header AND after the
# last row. The pre-existing before-blank is tested by the docs/contracts
# above; this block covers the after-blank that was missing.


def _table_rows_count(html: str) -> int:
    """Count ``<tr>`` rows across the document. Used to detect phantom
    rows injected by the greedy table parser."""
    return html.count("<tr>")


def test_render_table_followed_by_text_blank_line_inserted() -> None:
    """Text immediately after a table row (no blank between) must NOT be
    absorbed into the table. Regression for the publish-preview
    table-eating bug."""
    md = (
        "前置段落\n\n"
        "| 列1 | 列2 |\n"
        "|---|---|\n"
        "| a | b |\n"
        "| c | d |\n"
        "表格下面的文字，应该在外面\n\n"
        "下一段\n"
    )
    html = render_markdown_to_wechat_html(md, "moyu-green")

    # The text after the table must appear AFTER </table>, not inside.
    table_close = html.find("</table>")
    text_pos = html.find("表格下面的文字")
    assert table_close != -1, "table element not found in output"
    assert text_pos != -1, "expected text missing from output"
    assert text_pos > table_close, (
        f"text appears at {text_pos}, table closes at {table_close} — "
        "text was absorbed into the table"
    )
    # And it should be wrapped in <p>, not a <td>.
    assert "<p " in html[table_close:text_pos + 30]


def test_render_table_followed_by_paragraph_correct_row_count() -> None:
    """Greedy parser would create a phantom row for the trailing text;
    after the fix we must have exactly 2 body rows (a/b, c/d)."""
    md = (
        "| 列1 | 列2 |\n"
        "|---|---|\n"
        "| a | b |\n"
        "| c | d |\n"
        "下面文字\n"
    )
    html = render_markdown_to_wechat_html(md, "moyu-green")
    # 1 header row + 2 body rows = 3 total. Greedy parser would give 4.
    assert _table_rows_count(html) == 3, (
        f"expected 3 rows (1 header + 2 body), got {_table_rows_count(html)}"
    )


def test_render_table_followed_by_list_blank_line_inserted() -> None:
    """Lists immediately after a table (no blank) must terminate the
    table and render as a list, not be absorbed."""
    md = (
        "| 列1 | 列2 |\n"
        "|---|---|\n"
        "| a | b |\n"
        "- 列表项\n"
    )
    html = render_markdown_to_wechat_html(md, "moyu-green")
    # Only the single body row + 1 header = 2 rows.
    assert _table_rows_count(html) == 2
    # List rendered separately after </table>.
    table_close = html.find("</table>")
    list_pos = html.find("<ul ")
    assert list_pos > table_close


def test_render_table_followed_by_blank_then_text_unchanged() -> None:
    """The original case the user 'fixes' — explicit blank between table
    and text. Must still work; the normalizer should not double-blank."""
    md = (
        "| 列1 | 列2 |\n"
        "|---|---|\n"
        "| a | b |\n\n"
        "下面文字\n"
    )
    html = render_markdown_to_wechat_html(md, "moyu-green")
    table_close = html.find("</table>")
    text_pos = html.find("下面文字")
    assert text_pos > table_close


def test_render_table_no_header_blank_line_inserted_before() -> None:
    """Pre-existing behaviour: header missing blank before it must still
    get a blank inserted (otherwise the table isn't recognized at all)."""
    md = (
        "上一段\n"
        "| 列1 | 列2 |\n"
        "|---|---|\n"
        "| a | b |\n\n"
        "下面\n"
    )
    html = render_markdown_to_wechat_html(md, "moyu-green")
    # Should now have a table.
    assert "<table" in html
    # Header row exists.
    assert _table_rows_count(html) == 2  # 1 header + 1 body


def test_render_multiple_tables_in_one_doc() -> None:
    """Sequential tables separated by text — each boundary must be
    normalized correctly."""
    md = (
        "| A1 | A2 |\n"
        "|---|---|\n"
        "| a1 | a2 |\n"
        "中间文字\n\n"
        "| B1 | B2 |\n"
        "|---|---|\n"
        "| b1 | b2 |\n"
        "结尾文字\n"
    )
    html = render_markdown_to_wechat_html(md, "moyu-green")
    # Two tables, each with 1 header + 1 body = 2 rows. Total 4 rows.
    # Greedy parser would concatenate everything into one table.
    assert html.count("<table") == 2
    assert _table_rows_count(html) == 4
    # Middle text is BETWEEN the two </table><table>, not inside either.
    first_close = html.find("</table>")
    second_open = html.find("<table", first_close)
    middle_pos = html.find("中间文字")
    assert first_close < middle_pos < second_open


def test_list_themes():
    themes = list_themes()
    assert any(t["id"] == "moyu-green" for t in themes)
    assert all("display_name" in t and "accent" in t for t in themes)


# ---------- validators ----------


def test_validators_clean_html_no_errors():
    html = '<section><p style="color:#333">合规内容</p></section>'
    errors, warnings = validate_gzh_html(html)
    assert errors == []


def test_validators_detects_class_div_style():
    html = '<div class="x"><style>p{color:red}</style>bad</div>'
    errors, _ = validate_gzh_html(html)
    # class / div / style 都触发 error
    joined = " ".join(errors)
    assert "class" in joined
    assert "div" in joined or "<div>" in joined
    assert "<style>" in joined


def test_validators_leaf_is_warning_not_error():
    # API 路径: leaf 不是 error (粘贴路径才必须)
    html = "<p>无 leaf 包裹</p>"
    errors, warnings = validate_gzh_html(html)
    assert errors == []
    # 但给 warning (有 span 但无 leaf 才 warn; <p> 无 span 不 warn)
    # 此处 <p> 无 span → 不触发 leaf warning, 仅验证不报 error
    assert "leaf" not in " ".join(errors)


def test_validators_grid_and_var_detected():
    html = '<section style="display:grid;color:var(--x)">bad</section>'
    errors, _ = validate_gzh_html(html)
    joined = " ".join(errors)
    assert "grid" in joined
    assert "var" in joined or "CSS 变量" in joined


# ---------- mermaid ----------


def test_mermaid_no_mmdc_returns_original(monkeypatch):
    monkeypatch.setattr(
        "app.adapters.publishing.render.mermaid.check_mmdc", lambda: None
    )
    md = "```mermaid\ngraph TD\nA-->B\n```\n"
    new_md, pngs = render_mermaid_blocks(md, Path("/tmp/unused"))
    assert new_md == md  # 原样 (降级)
    assert pngs == []


def test_mermaid_replaces_blocks_when_rendered(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "app.adapters.publishing.render.mermaid.check_mmdc", lambda: "/fake/mmdc"
    )
    # fake _render_one: 写一个假 png 占位 + 返回 True
    def fake_render_one(mmdc, code, img_path, *, width, scale):
        img_path.write_bytes(b"fake-png")
        return True

    monkeypatch.setattr(
        "app.adapters.publishing.render.mermaid._render_one", fake_render_one
    )
    md = "前\n\n```mermaid\ngraph TD\nA-->B\n```\n\n后"
    new_md, pngs = render_mermaid_blocks(md, tmp_path)
    assert "![图 1](mermaid_01.png)" in new_md
    assert "```mermaid" not in new_md  # 块已替换
    assert len(pngs) == 1
    assert pngs[0].name == "mermaid_01.png"


def test_mermaid_render_failure_keeps_block(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "app.adapters.publishing.render.mermaid.check_mmdc", lambda: "/fake/mmdc"
    )
    monkeypatch.setattr(
        "app.adapters.publishing.render.mermaid._render_one",
        lambda *a, **k: False,  # 渲染失败
    )
    md = "```mermaid\ngraph TD\nA-->B\n```\n"
    new_md, pngs = render_mermaid_blocks(md, tmp_path)
    assert "```mermaid" in new_md  # 失败保留原块
    assert pngs == []
