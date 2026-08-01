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
