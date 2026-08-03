"""Image generation port — provider-agnostic text-to-image interface.

All image generation adapters (MiniMax / future DALL-E etc.) implement
``ImageGenerationPort``. The command handler (``generate_image``) calls
``generate`` on the adapter resolved from a stored IMAGE-modality
``LlmProviderConfig``.

Returns structured ``ImageGenerationResult`` (urls / b64) so callers can either
display directly or persist into object storage later.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class ImageGenerationRequest:
    """One text-to-image request.

    ``model_name`` + ``base_url`` come from the IMAGE config; ``aspect_ratio`` /
    ``n`` / ``response_format`` override the config's defaults; ``extra``
    carries optional advanced params (seed / prompt_optimizer / width / height /
    aigc_watermark / style).
    """

    prompt: str
    model_name: str  # e.g. image-01
    base_url: str
    aspect_ratio: Optional[str] = None
    n: int = 1
    response_format: str = "url"  # url | base64
    extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class GeneratedImage:
    url: Optional[str] = None
    b64_json: Optional[str] = None


@dataclass(frozen=True)
class ImageGenerationResult:
    images: list[GeneratedImage]
    success_count: int = 0
    failed_count: int = 0
    task_id: Optional[str] = None  # upstream generation task id (MiniMax `id`)


@runtime_checkable
class ImageGenerationPort(Protocol):
    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        ...


__all__ = [
    "ImageGenerationRequest",
    "GeneratedImage",
    "ImageGenerationResult",
    "ImageGenerationPort",
]
