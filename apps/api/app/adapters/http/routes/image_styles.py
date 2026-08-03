"""Image style HTTP routes — 文生图风格配置 CRUD (migration 0024).

Pure config CRUD: list / create / get / update / delete. Not wired into the
image-generation API (that's a later step).
"""
from __future__ import annotations

import uuid
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence.image_style_repository import ImageStyleRepositoryImpl
from app.domain.imaging.image_style import ImageStyle
from app.domain.shared.errors import NotFoundError
from app.infrastructure.db.session import get_session

router = APIRouter()

Purpose = Literal["COVER", "BODY", "GENERAL"]


class CreateImageStyleBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    purpose: Purpose = "GENERAL"
    prompt: str = Field(min_length=1)
    aspect_ratio: Optional[str] = Field(default=None, max_length=16)
    is_active: bool = True


class UpdateImageStyleBody(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    purpose: Optional[Purpose] = None
    prompt: Optional[str] = Field(default=None, min_length=1)
    aspect_ratio: Optional[str] = Field(default=None, max_length=16)
    is_active: Optional[bool] = None


def _container(session: AsyncSession):
    return {"styles": ImageStyleRepositoryImpl(session)}


def _to_dict(s: ImageStyle) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "name": s.name,
        "purpose": s.purpose,
        "prompt": s.prompt,
        "aspect_ratio": s.aspect_ratio,
        "is_active": s.is_active,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "updated_at": s.updated_at.isoformat() if s.updated_at else None,
    }


@router.get("")
async def list_styles(
    purpose: Optional[Purpose] = None,
    only_active: bool = False,
    session: AsyncSession = Depends(get_session),
):
    deps = _container(session)
    rows = await deps["styles"].list(only_active=only_active, purpose=purpose)
    return {"data": [_to_dict(s) for s in rows]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_style(
    body: CreateImageStyleBody, session: AsyncSession = Depends(get_session)
):
    deps = _container(session)
    style = ImageStyle(
        name=body.name,
        purpose=body.purpose,
        prompt=body.prompt,
        aspect_ratio=body.aspect_ratio,
        is_active=body.is_active,
    )
    await deps["styles"].add(style)
    return {"data": _to_dict(style)}


@router.get("/{style_id}")
async def get_style(style_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    style = await deps["styles"].get(style_id)
    if style is None:
        raise NotFoundError("image style not found")
    return {"data": _to_dict(style)}


@router.patch("/{style_id}")
async def update_style(
    style_id: uuid.UUID,
    body: UpdateImageStyleBody,
    session: AsyncSession = Depends(get_session),
):
    deps = _container(session)
    style = await deps["styles"].get(style_id)
    if style is None:
        raise NotFoundError("image style not found")
    if body.name is not None:
        style.name = body.name
    if body.purpose is not None:
        style.purpose = body.purpose
    if body.prompt is not None:
        style.prompt = body.prompt
    if body.aspect_ratio is not None:
        style.aspect_ratio = body.aspect_ratio
    if body.is_active is not None:
        style.is_active = body.is_active
    await deps["styles"].update(style)
    return {"data": _to_dict(style)}


@router.delete("/{style_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_style(
    style_id: uuid.UUID, session: AsyncSession = Depends(get_session)
):
    deps = _container(session)
    style = await deps["styles"].get(style_id)
    if style is None:
        raise NotFoundError("image style not found")
    await deps["styles"].delete(style_id)
    return {}
