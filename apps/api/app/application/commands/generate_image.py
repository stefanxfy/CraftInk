"""Generate image command — 文生图编排 (MiniMax image generation).

Resolves an IMAGE-modality ``LlmProviderConfig`` (explicit ``provider_id`` or
the first active one), builds an ``ImageGenerationPort`` via
``ImageAdapterFactory``, and invokes ``generate``. Returns the provider's
result (image urls / base64) verbatim — persistence into object storage is a
later concern (out of scope for the base capability).
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Optional

from app.adapters.imaging.factory import ImageAdapterFactory
from app.application.ports.image_generation import (
    ImageGenerationRequest,
    ImageGenerationResult,
)
from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import NotFoundError, ValidationError

logger = logging.getLogger(__name__)


@dataclass
class GenerateImageCommand:
    prompt: str
    aspect_ratio: Optional[str] = None
    n: int = 1
    response_format: Optional[str] = None  # None → config settings
    model: Optional[str] = None  # None → config model_name
    provider_id: Optional[uuid.UUID] = None  # None → first active IMAGE config
    extra: dict = field(default_factory=dict)  # vendor-specific passthrough


class GenerateImageHandler:
    def __init__(self, *, repo, factory: ImageAdapterFactory | None = None) -> None:
        self._repo = repo
        self._factory = factory or ImageAdapterFactory()

    async def execute(
        self, cmd: GenerateImageCommand
    ) -> tuple[LlmProviderConfig, ImageGenerationResult]:
        config = await self._resolve_config(cmd.provider_id)
        provider = self._factory.build(config)
        settings = config.settings or {}
        request = ImageGenerationRequest(
            prompt=cmd.prompt,
            model_name=cmd.model or config.model_name,
            base_url=config.base_url,
            aspect_ratio=cmd.aspect_ratio or settings.get("aspect_ratio"),
            n=cmd.n,
            response_format=cmd.response_format or str(settings.get("response_format", "url")),
            extra=dict(cmd.extra),
        )
        result = await provider.generate(request)
        logger.info(
            "image generated: provider=%s model=%s success=%d failed=%d",
            config.display_name,
            config.model_name,
            result.success_count,
            result.failed_count,
        )
        return config, result

    async def _resolve_config(self, provider_id: Optional[uuid.UUID]) -> LlmProviderConfig:
        if provider_id is not None:
            config = await self._repo.get(provider_id)
            if config is None:
                raise NotFoundError(f"image provider {provider_id} not found")
            if config.modality != "IMAGE":
                raise ValidationError(
                    f"provider {provider_id} is not an IMAGE-modality config "
                    f"(got {config.modality})",
                )
            if not config.is_active:
                raise ValidationError(f"provider {provider_id} is not active")
            return config
        # auto-resolve: first active IMAGE config
        rows = await self._repo.list(only_active=True)
        for r in rows:
            if r.modality == "IMAGE":
                return r
        raise NotFoundError(
            "no active IMAGE-modality provider configured; "
            "add one in Settings → LLM Providers",
            details={"hint": "POST /v1/llm-providers with modality=IMAGE"},
        )


__all__ = ["GenerateImageCommand", "GenerateImageHandler"]
