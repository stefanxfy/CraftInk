"""MD → 微信内联 HTML 确定性主题渲染 (design §4.2 ①层).

输入: markdown + theme (元素内联样式) + annotations (可选, Phase 4 LLM 美化)
输出: 微信内联 HTML 片段 (全内联 style, 无 class/id/<style>, ``html.parser``
保留片段原样, 不包 <html><body> 外壳)。

微信兼容 (参考 wenyan-core): 剥 ``class``/``id``/``<style>``/``<script>``,
元素样式全内联。简洁主题用 ``border-left`` 实色 (非伪元素), 避开伪元素实体化;
代码块用 ``<pre>`` 内联深色样式 (走 API 路径 ``draft/add``, 不需代码块
``&nbsp;`` 化 —— 那是粘贴路径的 hack)。
"""
from __future__ import annotations

import logging
from typing import Any, Optional

import markdown as _md
from bs4 import BeautifulSoup, NavigableString
from pygments import lex
from pygments.lexers import get_lexer_by_name
from pygments.token import Token
from pygments.util import ClassNotFound

from app.adapters.publishing.render.themes.moyu_green import THEME as _MOYU_GREEN
from app.adapters.publishing.render.validators import (
    validate_gzh_html,
    validate_theme_styles,
)

logger = logging.getLogger(__name__)

# 主题注册表; 加主题 = import + 在此注册一行。
_THEMES: dict[str, dict[str, Any]] = {
    "moyu-green": _MOYU_GREEN,
}


def get_theme(theme_id: str) -> dict[str, Any]:
    theme = _THEMES.get(theme_id)
    if theme is None:
        raise ValueError(f"未知主题: {theme_id}; 可选: {sorted(_THEMES)}")
    return theme


def list_themes() -> list[dict[str, Any]]:
    """前端主题选择用: [{id, display_name, accent}]."""
    return [
        {"id": t["id"], "display_name": t["display_name"], "accent": t["accent"]}
        for t in _THEMES.values()
    ]


def render_markdown_to_wechat_html(
    markdown_text: str,
    theme_id: str = "moyu-green",
    annotations: Optional[dict[str, Any]] = None,
) -> str:
    """MD + 主题 → 微信内联 HTML 片段。

    ``annotations`` 是 Phase 4 LLM 美化产出的主题无关标注 (关键词下划线等),
    本期 ``_apply_annotations`` 为占位 (Phase 4 实现)。
    """
    theme = get_theme(theme_id)
    styles: dict[str, str] = theme["styles"]
    # python-markdown 解析 (tables + fenced_code; 不用 codehilite 避免 class)。
    # 预处理: python-markdown 比 Cherry/GFM 严格 (表格头前必须空行), 补空行,
    # 否则前端预览正常的表格在发布渲染里漏成原文本。
    html_body = _md.markdown(_normalize_md(markdown_text), extensions=["tables", "fenced_code"])
    soup = BeautifulSoup(html_body, "html.parser")
    _highlight_code(soup)  # 代码块语法高亮 (必须在 strip 前: 读 code 的 language-x class)
    _strip_unsafe(soup)
    _apply_styles(soup, styles)
    _style_code_blocks(soup)  # 代码块 → macOS 风格 (覆盖默认 pre 样式)
    if annotations:
        _apply_annotations(soup, annotations, theme)
    # 微信合规守门 (design §4.6): render 末尾兜底校验。违规 (class/id/<style>/
    # display:inline-block/文本标签 width 等) → raise, 避免残缺 HTML 发微信被过滤。
    # 之前 span+width/height 圆点消失就是这样漏到微信端才发现的; 现在守门前置。
    html_str = str(soup)
    gzh_errors, gzh_warnings = validate_gzh_html(html_str)
    for w in gzh_warnings:
        logger.warning("render 微信合规 warning: %s", w)
    errors = gzh_errors + validate_theme_styles(styles)
    if errors:
        raise ValueError(
            f"微信 HTML 合规校验失败 ({len(errors)} 处):\n"
            + "\n".join(f"  - {e}" for e in errors)
        )
    return html_str


def _normalize_md(md_text: str) -> str:
    """预处理 MD, 让 python-markdown (比 Cherry/GFM 严格) 正确渲染。

    两处表格边界都需要 python-markdown 严格遵守:

    1. **表格前**: ``tables`` 扩展要求 header 行前有空行, 否则整段
       | header | 变成普通段落。Cherry (前端预览) 不要求, 所以同一份 MD
       前端正常但发布渲染漏表格成原文本 → 补空行。

    2. **表格后**: python-markdown 的 ``tables`` 扩展对表格"贪心" — 分隔
       行之后、下一个空行或文件结束之前的**所有非空行**都被吞进表格,
       即便没有 ``|`` 也被当成单列行(其它列留空)。这导致表格紧跟正文
       时, 正文被吃成表格的最后一行, 渲染裂掉 (2026-08-01 bug)。→
       退出表格前补空行终止表格。

    用 ``in_table`` 状态机走一遍: 检测到 ``|---|---|`` (分隔) 切 IN,
    在 IN 状态遇到非表格行就补空行 + 切 OUT。
    """
    lines = md_text.split("\n")
    out: list[str] = []
    in_table = False
    for line in lines:
        if _is_table_separator(line):
            # 进入表格: out[-1] 是 header. 若 header 前一行非空 → 插空行
            if len(out) >= 2 and out[-2].strip() != "":
                out.insert(len(out) - 1, "")
            in_table = True
        elif in_table and not _is_table_row(line):
            # 退出表格: 当前行不是表格行。空行本身就是终止符, 不补;
            # 非空行(正文/列表/代码块围栏/标题等)会被吞成表格行 →
            # 显式插空行先终止表格。
            if line.strip() != "":
                out.append("")
            in_table = False
        out.append(line)
    return "\n".join(out)


def _is_table_row(line: str) -> bool:
    """表格体行至少含一个 ``|``。分隔行由 ``_is_table_separator`` 单独识别。"""
    return "|" in line and not _is_table_separator(line)


def _is_table_separator(line: str) -> bool:
    """识别表格分隔行 (|---|、|:--:| 等), 用于 _normalize_md 定位表格头。"""
    s = line.strip()
    if not s or "-" not in s or "|" not in s:
        return False
    return all(c in "|-: " for c in s)


def _strip_unsafe(soup: BeautifulSoup) -> None:
    """剥 <style>/<script>; 剥所有 class/id 属性 (公众号会过滤)."""
    for tag in soup(["style", "script"]):
        tag.decompose()
    for el in soup.find_all(True):
        for attr in list(el.attrs):
            if attr in ("class", "id"):
                del el[attr]


def _apply_styles(soup: BeautifulSoup, styles: dict[str, str]) -> None:
    """给各元素套主题内联 style。``pre > code`` 跳过 (用 pre 整体样式)."""
    for tag_name, style in styles.items():
        for el in soup.find_all(tag_name):
            if tag_name == "code" and el.find_parent("pre") is not None:
                continue
            existing = el.get("style", "")
            el["style"] = f"{style};{existing}".strip(";") if existing else style


# 代码块语法高亮配色 (复刻亮色代码片段, 2026-08-01)。放 renderer 级 — 与下方
# _MAC_* 一致, 代码块样式本就跨主题通用, 不进 themes/moyu_green.py。默认
# (操作符/标点/普通 Name/文本) 不包 span, 继承 _MAC_PRE 的 #24292e。
_HIGHLIGHT = {
    "keyword": "#c792ea",   # Token.Keyword.*  紫
    "name": "#2196f3",      # Token.Name.Function/Class/Builtin/Decorator  蓝
    "number": "#ff9800",    # Token.Literal.Number.*  橙
    "string": "#4caf50",    # Token.Literal.String.*  绿
    "comment": "#808080",   # Token.Comment.*  灰 (斜体)
}


def _code_language(code) -> str | None:
    """从 fenced_code 输出的 ``class="language-x"`` 取语言别名。"""
    for cls in code.get("class", []) or []:
        if cls.startswith("language-"):
            return cls[len("language-"):]
    return None


def _color_for(ttype) -> tuple[str | None, bool]:
    """Pygments token → (颜色, 是否斜体)。未命中 → (None, False) 不包 span。"""
    if ttype in Token.Keyword:
        return _HIGHLIGHT["keyword"], False
    if ttype in Token.Comment:
        return _HIGHLIGHT["comment"], True
    if ttype in Token.Literal.Number:
        return _HIGHLIGHT["number"], False
    if ttype in Token.Literal.String:
        return _HIGHLIGHT["string"], False
    if (
        ttype in Token.Name.Function
        or ttype in Token.Name.Class
        or ttype in Token.Name.Builtin
        or ttype in Token.Name.Decorator
    ):
        return _HIGHLIGHT["name"], False
    return None, False


def _highlight_code(soup: BeautifulSoup) -> None:
    """代码块语法高亮: Pygments tokenize → 每 token 包内联 ``<span style=color>``。

    必须在 ``_strip_unsafe`` 之前调 (此时 ``code`` 还带 ``language-x`` class,
    strip 后就丢)。无 language / 未知别名 → 跳过不上色 (降级单色, 不抛)。

    换行在这步自己处理: token value 按 ``\\n`` 拆, 行间插 ``<br/>`` (直接挂
    code, 不进 span), 同色 token 跨行拆成多个同色 span。这样 ``_code_newlines_to_br``
    对高亮 code 是 no-op (已无 ``\\n``), 只对未高亮 code (无 language) 生效。

    微信公众号 ``draft/add`` 过滤 class/id/``<style>`` (见 ``_strip_unsafe``), 所以
    不能用 Pygments ``HtmlFormatter`` (产 ``<span class=k>`` + 外部 CSS), 必须全内联
    style。行内 ``code`` 不处理 (只 ``pre > code``)。
    """
    for code in soup.find_all("code"):
        if code.find_parent("pre") is None:
            continue  # 行内 code 不高亮
        lang = _code_language(code)
        if lang is None:
            continue
        try:
            lexer = get_lexer_by_name(lang, stripnl=False)
        except ClassNotFound:
            continue  # 未知别名 → 不上色
        text = code.get_text()
        code.clear()
        for ttype, value in lex(text, lexer):
            if not value:
                continue
            color, italic = _color_for(ttype)
            style = (
                f"color:{color};" + ("font-style:italic;" if italic else "")
                if color
                else None
            )
            # token value 内的 \n → 行间 <br/> (微信只识别 <br/>, 见 _style_code_blocks)
            for i, part in enumerate(value.split("\n")):
                if i > 0:
                    code.append(soup.new_tag("br"))
                if not part:
                    continue
                if style is None:
                    code.append(NavigableString(part))
                else:
                    span = soup.new_tag("span", attrs={"style": style})
                    span.append(NavigableString(part))
                    code.append(span)


# macOS 风格代码块 (白底 + 顶部红黄绿三圆点窗口栏)。公众号不支持 ::before
# 伪元素, 三圆点实体化为 <span> (参考 wenyan-core renderMacStyle)。
_MAC_DOT_COLORS = ("#ff5f56", "#ffbd2e", "#27c93f")  # 关闭/最小/最大
_MAC_WRAPPER = (
    "background:#ffffff;border-radius:8px;border:1px solid #e5e7eb;"
    "box-shadow:0 2px 8px rgba(0,0,0,0.05);overflow:hidden;margin:18px 0;"
)
# bar 无分界线 (无 border-bottom), 背景与 pre 统一白 (旧 #fafbfc 灰 + border-bottom
# 让 bar 和代码之间有突兀分界)。padding 收紧 (旧 10px 偏宽)。
_MAC_BAR = "padding:6px 14px;background:#ffffff;line-height:1.2;"
# 圆点用 Unicode ● + color (微信兼容)。旧实现是空 <span> 靠 width/height/
# display:inline-block/background 渲染色块 —— 微信 draft/add 会过滤 width/height/
# display, 圆点塌缩成无尺寸 → 发布后消失 (用户反馈 2026-08-01)。● 是文字字符,
# color 内联微信稳定保留 (代码高亮即用 color), font-size 控制圆点大小。
_MAC_DOT = "font-size:12px;margin-right:5px;"
_MAC_PRE = (
    "margin:0;padding:12px 16px;background:#ffffff;color:#24292e;"
    "font-size:13px;line-height:1.5;"
    "font-family:Menlo,Monaco,Consolas,'Liberation Mono',monospace;"
    "overflow-x:auto;white-space:pre;"
)


def _style_code_blocks(soup: BeautifulSoup) -> None:
    """代码块改 macOS 风格: 白底 + 顶部三圆点窗口栏 (红黄绿)。

    把每个 ``<pre>`` 包进一个 wrapper ``<section>``: 上方窗口栏 (三圆点 span),
    下方原 ``<pre>`` (样式重设为白底)。覆盖摸鱼绿主题的深绿 pre 样式。

    2026-08-01: 把 code 内的 ``\\n`` 转成 ``<br/>``。微信公众号
    ``draft/add`` 上传后会折叠 ``<pre>`` 内的连续空白 / 软换行
    (官方编辑器只识别 ``<br/>``, 不识别裸 ``\\n``), 不转就一行挤一起。
    前端预览不受影响 —— DOMPurify 接受 ``<br/>`` 在 ``<code>`` 内合法。
    """
    for pre in soup.find_all("pre"):
        # 先处理 code 内的换行 (必须在 wrap 之前, 否则 NavigableString 被搬动
        # 后重新挂到 soup 上, 修改它的字符串会被 bs4 当成普通修改 OK)。
        _code_newlines_to_br(pre, soup)
        bar = soup.new_tag("section", attrs={"style": _MAC_BAR})
        for color in _MAC_DOT_COLORS:
            dot = soup.new_tag("span", attrs={"style": f"{_MAC_DOT}color:{color};"})
            dot.append(NavigableString("●"))
            bar.append(dot)
        wrapper = soup.new_tag("section", attrs={"style": _MAC_WRAPPER})
        pre["style"] = _MAC_PRE
        pre.replace_with(wrapper)
        wrapper.append(bar)
        wrapper.append(pre)


def _code_newlines_to_br(pre, soup) -> None:
    """``<pre>`` 内每个 ``<code>`` 的 ``\\n`` → ``<br/>``。

    python-markdown ``fenced_code`` 输出 ``<code>`` 内一个 NavigableString
    ``"line1\\nline2\\n"``。拆成 [首段, <br/>, 行2, <br/>, ...]。

    边界: 开头 ``\\n`` 不前置 ``<br/>`` (那是 line 1 自身的换行, 微信空行
    不需要显式 br); 中间 ``\\n`` 全部替换为 ``<br/>``; 末尾 ``\\n`` 拆出
    一个空行 + 末尾 br (微信端会用 br 替代换行, 视觉一致)。
    """
    from bs4 import NavigableString

    for code in pre.find_all("code"):
        # 单字符串 fast path (python-markdown 输出恒为此形式)
        if len(list(code.children)) == 1 and code.string is not None:
            text = code.string
            lines = text.split("\n")
            code.clear()
            for i, line in enumerate(lines):
                if i > 0:
                    code.append(soup.new_tag("br"))
                if line:
                    code.append(NavigableString(line))
            return
        # 退化路径: 多文本节点或嵌套 — 仅在 fast path 未命中时跑
        _code_newlines_to_br_slow(code, soup)


def _code_newlines_to_br_slow(code, soup) -> None:
    """slow path: 把 code 内所有 NavigableString 的 ``\\n`` 拆开插入 ``<br/>``。

    仅在 fast path 未命中 (单字符串) 时跑, 防御性兜底。
    """
    from bs4 import NavigableString

    targets: list[tuple] = []
    for parent in code.find_all(string=False):  # Tag only, not NavigableString
        for idx, child in enumerate(list(parent.children)):
            if isinstance(child, NavigableString) and "\n" in str(child):
                targets.append((parent, idx, str(child)))
    for parent, idx, text in reversed(targets):
        lines = text.split("\n")
        new_nodes = []
        for i, line in enumerate(lines):
            if i > 0:
                new_nodes.append(soup.new_tag("br"))
            if line:
                new_nodes.append(NavigableString(line))
        original = list(parent.children)[idx]
        first = new_nodes[0] if new_nodes else None
        for node in new_nodes:
            original.insert_before(node)
        original.decompose()


def _apply_annotations(soup: BeautifulSoup, annotations: dict[str, Any], theme: dict[str, Any]) -> None:
    """Phase 4 LLM 美化标注消费: 关键词下划线 (主题无关).

    ``annotations = {"keywords": [...]}`` (BeautifyAnnotator 产出)。在
    ``p``/``li``/``blockquote`` 的文本节点里找 keyword, 包
    ``<span style=主题下划线>``; ``code``/``pre`` 内跳过 (代码不标记)。
    标注是内容层 (主题无关), 下划线样式来自主题 → 切主题重跑 render 时
    标注复用 (design §4.2 两层解耦)。
    """
    import re

    from bs4 import NavigableString, Tag

    keywords = (annotations or {}).get("keywords") or []
    # 长短语优先 (避免短词覆盖长词); 去重 + 长度上限
    kws = sorted({k for k in keywords if k and len(k) <= 30}, key=len, reverse=True)
    if not kws:
        return
    underline_style = (
        theme["styles"].get("underline")
        or "border-bottom:2px solid #A7F3D0;font-weight:600;"
    )
    pattern = re.compile("|".join(re.escape(k) for k in kws))
    for el in soup.find_all(["p", "li", "blockquote"]):
        for text_node in list(el.find_all(string=True)):
            parent = text_node.parent
            if parent is not None and parent.name in ("code", "pre"):
                continue
            text = str(text_node)
            if not pattern.search(text):
                continue
            parts = pattern.split(text)
            matches = pattern.findall(text)
            if not matches:
                continue
            new_nodes = []
            for i, part in enumerate(parts):
                if part:
                    new_nodes.append(NavigableString(part))
                if i < len(matches):
                    span = Tag(name="span", attrs={"style": underline_style})
                    span.append(NavigableString(matches[i]))
                    new_nodes.append(span)
            text_node.replace_with(*new_nodes)
