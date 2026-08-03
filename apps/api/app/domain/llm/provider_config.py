"""LlmProviderConfig domain entity — 一模态一配置 (migration 0023).

A single ``LlmProviderConfig`` represents **ONE modality's** service config
(TEXT/IMAGE/VIDEO/AUDIO). The same account spanning multiple modalities = one
config per modality (``api_key`` is repeated across them, but stored encrypted
once per row). ``modality`` tags the modality; ``settings`` (JSON dict) carries
modality-specific config; ``models`` is a list of same-modality model names;
``model_name`` is the default model the chat / image path invokes.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from app.domain.shared.aggregate import AggregateRoot
from app.domain.shared.errors import ValidationError


VALID_MODALITIES = ("TEXT", "IMAGE", "VIDEO", "AUDIO")

# TEXT config settings defaults — used by text_settings() when ``settings``
# omits a key. Lets legacy constructors (LlmProviderConfig(model_name="x", ...))
# work without passing any settings.
TEXT_SETTINGS_DEFAULTS: dict = {
    "temperature": 0.7,
    "max_tokens": 2048,
    "thinking_enabled": True,
    "timeout_seconds": 60,
}


@dataclass
class LlmProviderConfig(AggregateRoot):
    """One-modality provider config.

    ``modality`` + ``settings`` distinguish modalities:
      * TEXT  settings: {temperature, max_tokens, thinking_enabled, timeout_seconds}
      * IMAGE settings: {aspect_ratio, response_format, n}
      * VIDEO/AUDIO:    {} (no consumer yet)

    ``models`` is the list of same-modality model names; ``model_name`` is the
    default (the one ``build_chat_model`` / ``build_image_provider`` invoke).
    """

    display_name: str = ""
    preset_key: Optional[str] = None  # MINIMAX / GLM / CUSTOM
    modality: str = "TEXT"  # TEXT / IMAGE / VIDEO / AUDIO
    base_url: str = ""
    api_key_ciphertext: str = ""
    model_name: str = ""  # default model (typically one of `models`)
    models: list[str] = field(default_factory=list)  # same-modality model names
    settings: dict = field(default_factory=dict)  # modality-specific config JSON
    allow_private_network: bool = False
    is_active: bool = True
    last_connected_at: Optional[str] = None

    def text_settings(self) -> dict:
        """TEXT config's typed settings with defaults filled in.

        Only meaningful when ``modality == "TEXT"``. Returns a fresh dict so
        callers can mutate without touching the stored ``settings``.
        """
        return {**TEXT_SETTINGS_DEFAULTS, **self.settings}

    def __post_init__(self) -> None:
        if not self.display_name or len(self.display_name) > 120:
            raise ValidationError("display_name must be 1..120 chars")
        if self.preset_key is not None and self.preset_key not in {"MINIMAX", "GLM", "CUSTOM"}:
            raise ValidationError(
                f"preset_key must be one of MINIMAX/GLM/CUSTOM (got {self.preset_key})"
            )
        if self.modality not in VALID_MODALITIES:
            raise ValidationError(
                f"modality must be one of {VALID_MODALITIES} (got {self.modality})"
            )
        if not self.base_url or not self.base_url.startswith(("http://", "https://")):
            raise ValidationError("base_url must be http(s)://...", details={"base_url": self.base_url})
        if not self.api_key_ciphertext:
            raise ValidationError("api_key_ciphertext is required")
        if not isinstance(self.settings, dict):
            raise ValidationError("settings must be a dict")
        if self.model_name and len(self.model_name) > 120:
            raise ValidationError("model_name must be 0..120 chars")
        # TEXT settings range validation (only when caller supplied overrides).
        if self.modality == "TEXT" and self.settings:
            ts = self.text_settings()
            if "temperature" in self.settings and not (0.0 <= float(ts["temperature"]) <= 2.0):
                raise ValidationError("temperature must be 0.0..2.0")
            if "max_tokens" in self.settings and not (8 <= int(ts["max_tokens"]) <= 32_768):
                raise ValidationError("max_tokens must be 8..32768")
            if "timeout_seconds" in self.settings and not (1 <= int(ts["timeout_seconds"]) <= 600):
                raise ValidationError("timeout_seconds must be 1..600")
