"""微信 HTML 合规校验 (搬 gzh-design-skill ``validate_gzh_html.py``, 适配 API 路径).

确定性地检查公众号禁用项 (会被过滤/剥离的写法), 把 SKILL.md「平台红线」从
模型自觉变成发布前守门 (design §4.2)。走 API 路径 ``draft/add``, 故 ``<span leaf>``
包裹检查**降级为 WARNING** (leaf 是粘贴路径才需要; API 路径微信服务器直接存
HTML, 不需 leaf)。
"""
from __future__ import annotations

import re

# (正则, 说明) —— ERROR: 会被公众号编辑器/API 过滤或导致样式失效
FORBIDDEN: list[tuple[re.Pattern, str]] = [
    (re.compile(r"<style[\s>]", re.I), "<style> 标签会被过滤, 样式必须内联"),
    (re.compile(r"<script[\s>]", re.I), "<script> 标签会被过滤"),
    (re.compile(r"</?div[\s>]", re.I), "<div> 会被改写, 请用 <section>/<p>"),
    (re.compile(r"\sclass\s*=", re.I), "class 属性会被剥离, 请用内联 style"),
    (re.compile(r"\sid\s*=", re.I), "id 属性会被剥离"),
    (re.compile(r"position\s*:\s*(fixed|absolute|sticky)", re.I), "position fixed/absolute/sticky 不被支持"),
    (re.compile(r"float\s*:", re.I), "float 不被支持"),
    (re.compile(r"@media", re.I), "@media 媒体查询不被支持"),
    (re.compile(r"@keyframes", re.I), "@keyframes 动画不被支持"),
    (re.compile(r"display\s*:\s*grid", re.I), "display:grid 不被支持, 请用 flex"),
    (
        re.compile(r"display\s*:\s*inline-block", re.I),
        "display:inline-block 在微信端不可靠 (span 盒模型塌缩), 用 ● 字符/flex 替代",
    ),
    (re.compile(r"var\s*\(\s*--", re.I), "CSS 变量 var(--x) 不被支持, 请写死值"),
    (
        re.compile(r"url\s*\(\s*['\"]?https?://[^)]*\.(woff2?|ttf|otf|eof)", re.I),
        "外部字体不被支持",
    ),
]


def validate_gzh_html(html: str) -> tuple[list[str], list[str]]:
    """校验微信 HTML 合规。返回 ``(errors, warnings)``。

    ``errors`` = 必修 (会被公众号过滤, 发布前必须清零);
    ``warnings`` = 建议检查 (leaf 包裹/标点等, API 路径非阻塞)。
    """
    errors: list[str] = []
    warnings: list[str] = []

    for rx, msg in FORBIDDEN:
        hits = len(rx.findall(html))
        if hits:
            errors.append(f"{msg} (命中 {hits} 处)")

    # <span leaf> 包裹: API 路径降级为 WARNING (粘贴路径才必须)
    if "<span" in html and "leaf" not in html.lower():
        warnings.append("未使用 <span leaf> 包裹 (粘贴路径才需要; API 路径 draft/add 可选)")

    return errors, warnings


# 主题级校验: 文本/行内标签用盒模型 (width/height/display:inline-block) 是坑 ①
# (span 圆点塌缩)。块级/replaced (img/table/th/td/hr) 允许 width。HTML 级
# ``validate_gzh_html`` 查不了 width/height 在文本标签 (因 img/table 合法),
# 这里按 tag→style 精确区分 (design §4.6 守门)。
_TEXT_TAGS = frozenset({
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "blockquote", "pre", "code",
    "ul", "ol", "li", "a", "strong", "em", "del", "span", "underline",
})
_WIDTH_OK_TAGS = frozenset({"img", "table", "th", "td", "hr"})
_TEXT_TAG_FORBIDDEN_CSS = [
    # (?<![-\w]) 排除连字符/单词前缀: line-height / max-width / min-width 不算
    (re.compile(r"(?<![-\w])width\s*:", re.I), "width:"),
    (re.compile(r"(?<![-\w])height\s*:", re.I), "height:"),
    (re.compile(r"display\s*:\s*inline-block", re.I), "display:inline-block"),
    (re.compile(r"position\s*:", re.I), "position:"),
    (re.compile(r"float\s*:", re.I), "float:"),
]


def validate_theme_styles(styles: dict) -> list[str]:
    """主题 STYLES 字典合规校验 (design §4.6)。

    文本/行内标签 (``_TEXT_TAGS``) 的 style 值禁盒模型属性 (坑 ①: span 圆点
    塌缩)。``img``/``table``/``th``/``td``/``hr`` 允许 ``width``/``max-width``
    (块级/replaced)。返回 error 描述列表 (空 = 合规)。

    ``styles`` = 主题 ``STYLES`` dict (HTML tag → 内联 style 字符串)。
    """
    errors: list[str] = []
    for tag, style in styles.items():
        if tag not in _TEXT_TAGS:
            continue  # img/table/th/td/hr 等允许 width; 非文本标签不查
        for rx, prop in _TEXT_TAG_FORBIDDEN_CSS:
            if rx.search(style):
                errors.append(
                    f"<{tag}> style 含 {prop} (文本标签用盒模型在微信端塌缩, design §4.6 坑①)"
                )
    return errors
