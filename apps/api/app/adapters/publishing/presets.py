"""平台预设 (首发仅 WECHAT; 知乎/小红书预留 UI 占位, adapter 未实现)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PlatformPreset:
    key: str
    display_name: str
    description_zh: str
    enabled: bool  # False = UI 占位, 后端拒绝创建凭据/发布


WECHAT = PlatformPreset(
    key="wechat",
    display_name="微信公众号",
    description_zh="发布到微信公众号草稿箱",
    enabled=True,
)
ZHIHU = PlatformPreset(
    key="zhihu",
    display_name="知乎",
    description_zh="敬请期待",
    enabled=False,
)
XIAOHONGSHU = PlatformPreset(
    key="xiaohongshu",
    display_name="小红书",
    description_zh="敬请期待",
    enabled=False,
)

PRESETS: dict[str, PlatformPreset] = {p.key: p for p in [WECHAT, ZHIHU, XIAOHONGSHU]}
