"""Predefined LLM presets (T134 / D-06).

Both presets use the OpenAI-compatible transport under the hood; the only
difference is the default base URL, display name, and model flavour. Each
preset also declares how its ``thinking.type`` field is named on the wire
(per-vendor — GLM uses ``"enabled"``, MiniMax only accepts ``"adaptive"`` /
``"disabled"`` and rejects ``"enabled"`` with HTTP 400).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class ProviderPreset:
    preset_key: str
    display_name: str
    default_base_url: str
    default_model_name: str
    description_zh: str
    # Map an admin's boolean ``thinking_enabled`` to the wire-format
    # ``extra_body["thinking"]`` payload this vendor accepts. Returns ``None``
    # to omit thinking entirely (vendors without a CoT toggle — e.g. stock
    # OpenAI ChatCompletion, CUSTOM providers we don't recognise).
    thinking_mode_for: Callable[[bool], Optional[dict]] = lambda enabled: None


def _glm_thinking_mode(enabled: bool) -> Optional[dict]:
    """GLM (智谱) accepts ``{"type": "enabled" | "disabled"}``."""
    return {"type": "enabled"} if enabled else {"type": "disabled"}


def _minimax_thinking_mode(enabled: bool) -> Optional[dict]:
    """MiniMax accepts ``{"type": "adaptive" | "disabled"}`` ONLY — it
    rejects ``"enabled"`` with HTTP 400 invalid params. ``adaptive`` is
    the vendor's own auto-decide mode; it produces CoT when the model
    judges the prompt needs it.
    """
    return {"type": "adaptive"} if enabled else {"type": "disabled"}


MINIMAX_PRESET = ProviderPreset(
    preset_key="MINIMAX",
    display_name="minmax",
    default_base_url="https://api.minimax.chat/v1",
    default_model_name="minimax-text-01",
    description_zh="minmax 预置 · OpenAI 兼容协议",
    thinking_mode_for=_minimax_thinking_mode,
)

GLM_PRESET = ProviderPreset(
    preset_key="GLM",
    display_name="GLM (智谱)",
    default_base_url="https://open.bigmodel.cn/api/paas/v4",
    default_model_name="glm-4-plus",
    description_zh="智谱 GLM 预置 · OpenAI 兼容协议",
    thinking_mode_for=_glm_thinking_mode,
)


PRESETS: dict[str, ProviderPreset] = {
    MINIMAX_PRESET.preset_key: MINIMAX_PRESET,
    GLM_PRESET.preset_key: GLM_PRESET,
}
