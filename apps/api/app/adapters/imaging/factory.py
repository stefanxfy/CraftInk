"""Image generation factory — build an ImageGenerationPort from a stored config.

Mirrors ``WebSearchAdapterFactory``: decrypt the api key, pick the adapter by
``preset_key``. Adding a new image vendor = add a preset branch + an adapter.
CUSTOM image providers are rejected (every vendor's image API differs; no
generic adapter) — same stance as websearch.
"""
from __future__ import annotations

import logging

from app.adapters.imaging.minimax_adapter import MiniMaxImageAdapter
from app.application.ports.image_generation import ImageGenerationPort
from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import ValidationError
from app.infrastructure.security.api_key_cipher import ApiKeyCipher

logger = logging.getLogger(__name__)


class ImageAdapterFactory:
    def __init__(self, cipher: ApiKeyCipher | None = None) -> None:
        self._cipher = cipher or ApiKeyCipher()

    def build(self, config: LlmProviderConfig) -> ImageGenerationPort:
        if config.modality != "IMAGE":
            raise ValidationError(
                f"image adapter requires an IMAGE-modality config (got {config.modality})",
                details={"display_name": config.display_name},
            )
        if not config.model_name:
            raise ValidationError(
                "no default model_name on this IMAGE config",
                details={"display_name": config.display_name},
            )
        api_key = self._cipher.decrypt(config.api_key_ciphertext)
        if config.preset_key == "MINIMAX":
            return MiniMaxImageAdapter(
                api_key=api_key,
                base_url=config.base_url,
                model_name=config.model_name,
                timeout_seconds=int(config.settings.get("timeout_seconds", 60)),
            )
        raise ValidationError(
            f"no image adapter for preset_key={config.preset_key} "
            "(unknown preset_key / CUSTOM image providers not supported yet; "
            "add a preset + adapter in app.adapters.imaging)",
        )


__all__ = ["ImageAdapterFactory"]
