"""MiniMax text-to-image adapter.

POSTs ``base_url`` verbatim — ``base_url`` is the **full** image-generation
endpoint (provider-specific, e.g. ``https://api.minimaxi.com/v1/image_generation``).
Different vendors use different paths, so the adapter does NOT append a
hardcoded suffix; the config carries the complete URL.

Response ``data.image_urls`` (url) / ``data.image_base64`` (base64); errors in
``base_resp.status_code`` (1004 / 1008 / 1026 / ...). ⚠️ url valid 24h.

Ref: https://platform.minimaxi.com/docs/api-reference/image-generation-t2i
"""
from __future__ import annotations

import logging

import httpx

from app.adapters.imaging.error_translate import ImageGenerationError, translate_minimax_error
from app.application.ports.image_generation import (
    GeneratedImage,
    ImageGenerationPort,
    ImageGenerationRequest,
    ImageGenerationResult,
)

logger = logging.getLogger(__name__)


class MiniMaxImageAdapter(ImageGenerationPort):
    """MiniMax image-01 / image-01-live text-to-image."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model_name: str,
        timeout_seconds: int = 60,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model_name = model_name
        self._timeout = timeout_seconds

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        payload: dict = {
            "model": request.model_name or self._model_name,
            "prompt": request.prompt,
            "response_format": request.response_format,
            "n": request.n,
        }
        if request.aspect_ratio:
            payload["aspect_ratio"] = request.aspect_ratio
        if request.extra:
            payload.update(request.extra)

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        # base_url is the full image-generation endpoint (provider-specific).
        # POST it verbatim — different vendors use different paths, so we do
        # NOT append a hardcoded suffix.
        url = self._base_url

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise ImageGenerationError(
                f"minimax image unreachable: {exc}",
                code="PROVIDER_UNREACHABLE",
                retriable=True,
            ) from exc

        if resp.status_code >= 400:
            raise ImageGenerationError(
                f"minimax image http {resp.status_code}: {resp.text[:200]}",
                code="PROVIDER_UNREACHABLE",
                retriable=True,
            )

        body = resp.json()
        base_resp = body.get("base_resp") or {}
        status_code = int(base_resp.get("status_code", 0) or 0)
        if status_code != 0:
            raise translate_minimax_error(status_code, str(base_resp.get("status_msg", "")))

        data = body.get("data") or {}
        metadata = body.get("metadata") or {}
        if request.response_format == "base64":
            raw = data.get("image_base64") or []
            images = [GeneratedImage(b64_json=b) for b in raw]
        else:
            raw = data.get("image_urls") or []
            images = [GeneratedImage(url=u) for u in raw]

        return ImageGenerationResult(
            images=images,
            success_count=int(metadata.get("success_count", len(images))),
            failed_count=int(metadata.get("failed_count", 0) or 0),
            task_id=body.get("id"),
        )


__all__ = ["MiniMaxImageAdapter"]
