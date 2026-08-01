"""MD→微信 HTML 渲染层 (design §4.2 / §4.3).

- theme_renderer: MD + 主题 (+可选标注) → 微信内联 HTML (确定性, ①层)
- mermaid: MD 里 mermaid 块 → 本地 PNG (mmdc)
- themes/: 主题库 (首发摸鱼绿; 加主题 = 加模块 + 注册)
- validators: gzh 合规校验 (禁用项 + leaf 降级 WARNING)
"""
