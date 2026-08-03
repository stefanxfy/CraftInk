"""theme_renderer 代码块语法高亮测试 (复刻亮色代码片段配色, 2026-08-01).

theme_renderer 此前零测试覆盖 — 本文件聚焦新增的语法高亮, 兼顾微信兼容性
(全内联 span, 无 class/id) 和既有 macOS 风格 / 换行处理不被破坏。
"""
from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from app.adapters.publishing.render.theme_renderer import (
    render_markdown_to_wechat_html,
)


def _render(md: str) -> BeautifulSoup:
    return BeautifulSoup(render_markdown_to_wechat_html(md), "html.parser")


def _color_spans(pre) -> list[str]:
    """``pre`` 内带 ``color:`` 的高亮 span 的颜色值列表 (顺序保留)。

    macOS 窗口栏的红黄绿圆点 span 在 ``bar`` 里 (不在 ``pre`` 内) 且用
    ``background`` 不是 ``color``, 自然被过滤。
    """
    out: list[str] = []
    for s in (pre.find_all("span") if pre else []):
        for chunk in s.get("style", "").split(";"):
            chunk = chunk.strip()
            if chunk.startswith("color:"):
                out.append(chunk[len("color:"):])
                break
    return out


# ---- python 代码块: 各 token 配色 (截图值) ----


def test_python_keywords_get_purple():
    soup = _render("```python\nimport os\nif True:\n    pass\n```\n")
    assert "#c792ea" in _color_spans(soup.find("pre"))  # import/if/True/pass 紫


def test_python_strings_get_green():
    soup = _render('```python\nx = "hello"\n```\n')
    assert "#4caf50" in _color_spans(soup.find("pre"))


def test_python_numbers_get_orange():
    soup = _render("```python\nn = 42\n```\n")
    assert "#ff9800" in _color_spans(soup.find("pre"))


def test_python_comments_are_gray_and_italic():
    soup = _render("```python\n# a comment\n```\n")
    pre = soup.find("pre")
    matched = [
        s for s in pre.find_all("span")
        if "color:#808080" in s.get("style", "")
        and "font-style:italic" in s.get("style", "")
    ]
    assert matched, "comment must be gray (#808080) + italic"


def test_python_function_name_gets_blue():
    soup = _render("```python\ndef foo():\n    return 1\n```\n")
    assert "#2196f3" in _color_spans(soup.find("pre"))  # foo → Name.Function 蓝


# ---- 降级: 无 language / 未知 language 不抛、不上色 ----


def test_no_language_code_block_not_highlighted():
    soup = _render("```\nfor i in range(3):\n    pass\n```\n")
    assert _color_spans(soup.find("pre")) == []  # 无 color span


def test_unknown_language_does_not_raise_and_no_color():
    soup = _render("```xyzzy_unknown_lang\nsome code here\n```\n")
    assert _color_spans(soup.find("pre")) == []


# ---- 行内 code 不高亮 ----


def test_inline_code_not_highlighted():
    soup = _render("use `print()` to output\n")
    inline = soup.find("code")
    assert inline is not None
    assert inline.find("span") is None  # 行内 code 内无高亮 span


# ---- 微信兼容: 全内联 style, 无 class/id ----


def test_code_block_spans_are_inline_no_class_or_id():
    soup = _render("```python\nx = 1\n```\n")
    for s in soup.find("pre").find_all("span"):
        assert not s.has_attr("class")
        assert not s.has_attr("id")
        assert s.has_attr("style")


# ---- 换行: 多行代码块 \n → <br/> 仍生效 (高亮后不丢) ----


def test_multiline_code_block_has_br():
    soup = _render("```python\na = 1\nb = 2\n```\n")
    pre = soup.find("pre")
    assert pre is not None
    assert pre.find("br") is not None  # 两行 → 至少一个 <br/>


# ---- macOS 风格不被破坏: 仍有白底 + 三圆点窗口栏 ----


def test_macos_window_dots_still_present():
    soup = _render("```python\nx = 1\n```\n")
    # 圆点是 ● 字符 span (微信兼容: 不靠 width/height/display, 用 ● + color)
    dots = [s for s in soup.find_all("span") if s.get_text(strip=True) == "●"]
    assert len(dots) == 3
    styles = [s.get("style", "") for s in dots]
    assert any("#ff5f56" in st for st in styles)  # 红
    assert any("#ffbd2e" in st for st in styles)  # 黄
    assert any("#27c93f" in st for st in styles)  # 绿
    # 微信兼容: 无 width/height/display (draft/add 会过滤 → 旧实现圆点消失)
    for s in dots:
        assert "width:" not in s.get("style", "")
        assert "display:" not in s.get("style", "")


def test_bar_no_divider_and_unified_white_background():
    """用户反馈 (2026-08-01): bar 与代码之间不要分界线, 背景和代码块统一白
    (旧 #fafbfc 灰 + border-bottom 让 bar 突兀)。"""
    soup = _render("```python\nx = 1\n```\n")
    bar = next((s for s in soup.find_all("section") if s.find(string="●")), None)
    assert bar is not None
    assert "border-bottom" not in bar.get("style", "")  # 无分界线
    assert "background:#ffffff" in bar.get("style", "")  # 白底
    pre = soup.find("pre")
    assert "background:#ffffff" in pre.get("style", "")  # pre 也白底 → 统一


# ---- 微信合规守门 (validator 接 render + validate_theme_styles) ----


def test_validate_theme_styles_moyu_green_is_clean():
    """moyu-green 全套 STYLES 通过主题级校验 (无文本标签盒模型坑)."""
    from app.adapters.publishing.render.themes.moyu_green import STYLES
    from app.adapters.publishing.render.validators import validate_theme_styles

    assert validate_theme_styles(STYLES) == []


def test_validate_theme_styles_rejects_width_on_text_tag():
    from app.adapters.publishing.render.validators import validate_theme_styles

    errors = validate_theme_styles({"p": "width:50%;color:red;"})
    assert errors and any("width" in e for e in errors)


def test_validate_theme_styles_allows_width_on_block_tags():
    """img/table/th/td/hr 允许 width (块级/replaced, 非坑 ①)."""
    from app.adapters.publishing.render.validators import validate_theme_styles

    assert validate_theme_styles(
        {"table": "width:100%;", "img": "max-width:100%;", "th": "width:30%;"}
    ) == []


def test_validate_theme_styles_rejects_inline_block_on_span():
    from app.adapters.publishing.render.validators import validate_theme_styles

    errors = validate_theme_styles({"span": "display:inline-block;"})
    assert errors and any("inline-block" in e for e in errors)


def test_validate_gzh_html_catches_display_inline_block():
    from app.adapters.publishing.render.validators import validate_gzh_html

    errors, _ = validate_gzh_html('<span style="display:inline-block">x</span>')
    assert errors  # FORBIDDEN 命中


def test_render_raises_when_theme_has_forbidden_css(monkeypatch):
    """render 接 validator 硬守门: 主题 STYLES 含文本标签 width → render raise."""
    import app.adapters.publishing.render.theme_renderer as mod

    bad_p = mod._THEMES["moyu-green"]["styles"]["p"] + "width:50%;"
    monkeypatch.setitem(mod._THEMES["moyu-green"]["styles"], "p", bad_p)

    with pytest.raises(ValueError, match="微信 HTML 合规"):
        mod.render_markdown_to_wechat_html("段落\n")


def test_render_full_md_does_not_raise_for_moyu_green():
    """moyu-green 渲染含全部元素的 MD 不 raise (合规主题通过守门)."""
    from app.adapters.publishing.render.theme_renderer import render_markdown_to_wechat_html

    md = (
        "# 标题\n\n段落\n\n> 引用\n\n- 列表\n\n"
        "| a | b |\n| - | - |\n| 1 | 2 |\n\n`code`\n\n"
        "```python\nx = 1\n```\n"
    )
    html = render_markdown_to_wechat_html(md)
    assert "<section" in html  # 代码块 wrapper


def test_validate_theme_styles_line_height_not_flagged():
    """line-height / max-width 不是 height / width (lookbehind 排除连字符前缀)。

    回归守护: 曾因 ``height\\s*:`` 正则误匹配 ``line-height:`` 子串, 把 moyu-green
    全部文本标签判违规 → render 必 raise。lookbehind ``(?<![-\\w])`` 修复后须保持。
    """
    from app.adapters.publishing.render.validators import validate_theme_styles

    assert validate_theme_styles(
        {"p": "line-height:1.8;", "h1": "line-height:1.4;color:#111;"}
    ) == []
    # 而真正的独立 height 仍要拦
    errors = validate_theme_styles({"p": "height:50px;"})
    assert errors and any("height" in e for e in errors)
