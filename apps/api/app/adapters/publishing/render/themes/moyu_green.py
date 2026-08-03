"""摸鱼绿基础主题 (gzh 默认配色 emerald ``#059669``).

简洁版: 核心元素 (标题/正文/引用/代码/图片/列表/表格/分割线/链接) 的内联样式。
不实现 gzh 的花式组件 (封面卡/票据/时间线/目录卡) —— 那些作为后续增量主题
移植; 本主题用 ``border-left`` 实色竖线 (非 CSS 伪元素), 避开公众号不支持
``::before/::after`` 的问题 (design §4.2 正确性)。

换主题/换色 = 改这组 ``STYLES`` 值 (主色 ``ACCENT`` 一个变量贯穿)。
"""
from __future__ import annotations

ACCENT = "#059669"  # emerald 主色
ACCENT_DARK = "#064e3b"
ACCENT_LIGHT = "#ecfdf5"
ACCENT_BORDER = "#d1fae5"
TEXT = "#313131"
TEXT_DARK = "#1f1f1f"
MONO = "Menlo, Monaco, Consolas, 'Liberation Mono', monospace"

STYLES: dict[str, str] = {
    "h1": f"font-size:22px;font-weight:700;color:{TEXT_DARK};margin:24px 0 16px;line-height:1.4;",
    "h2": f"font-size:18px;font-weight:700;color:{TEXT_DARK};margin:24px 0 14px;padding-left:10px;border-left:4px solid {ACCENT};line-height:1.4;",
    "h3": f"font-size:16px;font-weight:600;color:{ACCENT_DARK};margin:20px 0 12px;line-height:1.4;",
    "p": f"color:{TEXT};font-size:15px;line-height:1.8;margin:0 0 16px;",
    "blockquote": f"background:{ACCENT_LIGHT};border-left:3px solid {ACCENT};padding:10px 14px;margin:16px 0;color:{TEXT};border-radius:0 6px 6px 0;font-size:14px;",
    "pre": f"background:{ACCENT_DARK};color:#d1fae5;padding:14px;border-radius:6px;overflow-x:auto;font-size:13px;line-height:1.6;margin:16px 0;font-family:{MONO};",
    "code": f"background:{ACCENT_LIGHT};color:{ACCENT_DARK};padding:2px 6px;border-radius:3px;font-size:13px;font-family:{MONO};",
    "ul": f"color:{TEXT};font-size:15px;line-height:1.8;margin:0 0 16px;padding-left:22px;",
    "ol": f"color:{TEXT};font-size:15px;line-height:1.8;margin:0 0 16px;padding-left:22px;",
    "li": "margin:4px 0;",
    "img": "max-width:100%;height:auto;display:block;margin:16px auto;border-radius:6px;",
    "hr": f"border:none;border-top:1px solid {ACCENT_BORDER};margin:20px 0;",
    "a": f"color:{ACCENT};text-decoration:underline;",
    "table": "width:100%;border-collapse:collapse;margin:16px 0;font-size:14px;",
    "th": f"background:{ACCENT_LIGHT};color:{ACCENT_DARK};padding:8px 10px;border:1px solid {ACCENT_BORDER};font-weight:600;text-align:left;",
    "td": f"padding:8px 10px;border:1px solid {ACCENT_BORDER};color:{TEXT};",
    "strong": f"color:{TEXT_DARK};font-weight:700;",
    "em": f"color:{TEXT};font-style:italic;",
    "del": "color:#9ca3af;text-decoration:line-through;",
    # 下划线标记 (Phase 4 LLM 美化消费): 主题无关标注的视觉层, 换主题换色。
    # key "underline" 不对应 HTML tag (theme_renderer._apply_annotations 专用)。
    "underline": f"border-bottom:2px solid {ACCENT_LIGHT};font-weight:600;",
}

THEME = {
    "id": "moyu-green",
    "display_name": "摸鱼绿",
    "accent": ACCENT,
    "styles": STYLES,
}
