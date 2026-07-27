"""HTTP routes for Settings → 提示词配置 (T-?).

Mirrors the structure of ``routes/llm_providers.py`` (T138 / US6) —
inline Pydantic bodies, ``Depends(get_session)``, ``{"data": ...}``
envelope. The application-layer handlers own the validation logic;
this file only translates wire → command → response.

Endpoints (all under ``/v1/prompts``):

  - ``GET    /``                    → list (preview + metadata, no live text)
  - ``GET    /{key}``               → detail (full text + default + risk_level)
  - ``PUT    /{key}``               → update (text + acknowledge_risk)
  - ``POST   /{key}/restore``       → restore default
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence.prompt_repository import PromptRepositoryImpl
from app.application.commands.prompts import (
    GetPromptCommand,
    GetPromptHandler,
    ListPromptsCommand,
    ListPromptsHandler,
    RestorePromptCommand,
    RestorePromptHandler,
    UpdatePromptCommand,
    UpdatePromptHandler,
)
from app.domain.shared.errors import ValidationError
from app.infrastructure.db.session import get_session

logger = logging.getLogger(__name__)


router = APIRouter()


# -------- pydantic bodies --------


class UpdatePromptBody(BaseModel):
    text: str = Field(min_length=1)
    # Required true only when the key's ``risk_level == "advanced"``.
    # The server enforces it independently — UI also gates the Save
    # button on a confirmation checkbox (defense in depth).
    acknowledge_risk: bool = False


# -------- helpers --------


def _container(session: AsyncSession) -> dict[str, Any]:
    return {"prompts": PromptRepositoryImpl(session)}


def _detail_dict(result) -> dict[str, Any]:
    """Serialise an ``UpdatePromptResult`` / ``RestorePromptResult`` for
    the wire. Both carry ``key``, ``text``, ``updated_at``."""
    return {
        "key": result.key,
        "text": result.text,
        "updated_at": result.updated_at,
    }


def _list_dict(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"data": items}


# -------- list --------


@router.get("")
async def list_prompts(session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    handler = ListPromptsHandler(repo=deps["prompts"])
    result = await handler.execute(ListPromptsCommand())
    return _list_dict(result.items)


# -------- detail --------


@router.get("/{key}")
async def get_prompt(key: str, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    handler = GetPromptHandler(repo=deps["prompts"])
    result = await handler.execute(GetPromptCommand(key=key))
    return {
        "data": {
            "key": result.key,
            "text": result.text,
            "default": result.default,
            "risk_level": result.risk_level,
            "description": result.description,
            "updated_at": result.updated_at,
        }
    }


# -------- update --------


@router.put("/{key}")
async def update_prompt(
    key: str,
    body: UpdatePromptBody,
    session: AsyncSession = Depends(get_session),
):
    deps = _container(session)
    handler = UpdatePromptHandler(repo=deps["prompts"])
    result = await handler.execute(
        UpdatePromptCommand(
            key=key,
            text=body.text,
            acknowledge_risk=body.acknowledge_risk,
        )
    )
    return {
        "data": _detail_dict(result),
    }


# -------- restore --------


@router.post("/{key}/restore", status_code=status.HTTP_200_OK)
async def restore_prompt(key: str, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    handler = RestorePromptHandler(repo=deps["prompts"])
    result = await handler.execute(RestorePromptCommand(key=key))
    return {
        "data": _detail_dict(result),
    }


__all__ = ["router"]