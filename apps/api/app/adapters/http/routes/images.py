"""Image generation HTTP routes — 文生图基础能力 (POST /v1/images/generate).

Mounted under ``/v1/images`` (see ``router.py``). Synchronous: MiniMax returns
images in a few seconds; a timeout surfaces as ``ImageGenerationError``.
"""
from __future__ import annotations

import uuid
from typing import Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence.llm_repository import LlmProviderRepositoryImpl
from app.application.commands.generate_image import GenerateImageCommand, GenerateImageHandler
from app.infrastructure.db.session import get_session

router = APIRouter()


class GenerateImageBody(BaseModel):
    prompt: str = Field(min_length=1, max_length=1500)
    aspect_ratio: Optional[str] = Field(default=None, max_length=16)
    n: int = Field(default=1, ge=1, le=9)
    response_format: Optional[Literal["url", "base64"]] = None  # None → config settings
    model: Optional[str] = Field(default=None, max_length=120)  # None → config model_name
    provider_id: Optional[uuid.UUID] = None  # None → auto first active IMAGE config
    # Vendor-specific params (MiniMax width/height/seed/prompt_optimizer/
    # aigc_watermark/style) passed through verbatim to the adapter payload.
    extra: dict = Field(default_factory=dict)


def _container(session: AsyncSession):
    return {"providers": LlmProviderRepositoryImpl(session)}


@router.post("/generate")
async def generate_image(
    body: GenerateImageBody, session: AsyncSession = Depends(get_session)
):
    deps = _container(session)
    handler = GenerateImageHandler(repo=deps["providers"])
    _config, result = await handler.execute(
        GenerateImageCommand(
            prompt=body.prompt,
            aspect_ratio=body.aspect_ratio,
            n=body.n,
            response_format=body.response_format,
            model=body.model,
            provider_id=body.provider_id,
            extra=dict(body.extra),
        )
    )
    return {
        "data": {
            "images": [
                {"url": img.url, "b64_json": img.b64_json} for img in result.images
            ],
            "success_count": result.success_count,
            "failed_count": result.failed_count,
            "task_id": result.task_id,
        }
    }
