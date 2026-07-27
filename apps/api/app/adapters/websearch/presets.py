"""Predefined web search provider presets.

Mirrors ``app/adapters/llm/presets.py`` but for web search engines. Each preset
fixes the default base URL + display name; the API key is per-config (encrypted
via ApiKeyCipher). Adding a new vendor = add a preset here + an adapter in this
package + a branch in ``WebSearchAdapterFactory``.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WebSearchPreset:
    preset_key: str
    display_name: str
    default_base_url: str
    description_zh: str


BOCHA_PRESET = WebSearchPreset(
    preset_key="BOCHA",
    display_name="博查 Bocha",
    default_base_url="https://api.bochaai.com",
    description_zh="博查 AI 搜索 · 国内可用 · 返回网页摘要",
)

TAVILY_PRESET = WebSearchPreset(
    preset_key="TAVILY",
    display_name="Tavily",
    default_base_url="https://api.tavily.com",
    description_zh="Tavily · 面向 LLM 的搜索 · 海外(需出网)",
)


PRESETS: dict[str, WebSearchPreset] = {
    BOCHA_PRESET.preset_key: BOCHA_PRESET,
    TAVILY_PRESET.preset_key: TAVILY_PRESET,
}


__all__ = ["WebSearchPreset", "BOCHA_PRESET", "TAVILY_PRESET", "PRESETS"]
