"""Web search provider HTTP routes.

Mirrors ``routes/llm_providers.py``: CRUD + ``/{id}/test`` + ``/presets``. API
keys are never returned in plaintext — only ``cipher.masked(...)``. Failover
order is ``priority`` (0 = default / highest); ``is_active`` gates candidacy.
"""
from __future__ import annotations

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, HttpUrl, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence.web_search_repository import WebSearchProviderRepositoryImpl
from app.adapters.websearch.presets import PRESETS
from app.application.commands.web_search_provider import (
    CreateWebSearchProviderCommand,
    CreateWebSearchProviderHandler,
    TestWebSearchConnectionCommand,
    TestWebSearchConnectionHandler,
)
from app.domain.shared.errors import NotFoundError, SecurityError
from app.domain.websearch.search_provider_config import WebSearchProviderConfig
from app.infrastructure.db.session import get_session
from app.infrastructure.security.api_key_cipher import ApiKeyCipher
from app.infrastructure.security.url_guard import UrlSafetyGuard

router = APIRouter()

_ALLOWED_FRESHNESS = {"noLimit", "oneDay", "oneWeek", "oneMonth", "oneYear"}


class CreateProviderBody(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)
    preset_key: Optional[str] = "BOCHA"  # BOCHA / TAVILY
    base_url: Optional[HttpUrl] = None  # 留空 → 用预设默认 base_url
    api_key: str = Field(min_length=4, max_length=512)
    count_default: int = Field(default=8, ge=1, le=20)
    timeout_seconds: int = Field(default=30, ge=1, le=120)
    freshness: Optional[str] = None
    is_active: bool = True
    priority: int = Field(default=0, ge=0)

    @field_validator("preset_key")
    @classmethod
    def _preset_ok(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in {"BOCHA", "TAVILY"}:
            raise ValueError("preset_key must be BOCHA/TAVILY")
        return v

    @field_validator("freshness")
    @classmethod
    def _freshness_ok(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in _ALLOWED_FRESHNESS:
            raise ValueError(f"freshness must be one of {sorted(_ALLOWED_FRESHNESS)} or null")
        return v

    @field_validator("base_url")
    @classmethod
    def _url_safe(cls, v: Optional[HttpUrl]) -> Optional[HttpUrl]:
        if v is not None:
            UrlSafetyGuard().validate(str(v), allow_private_network=False)
        return v


class UpdateProviderBody(BaseModel):
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    base_url: Optional[HttpUrl] = None
    api_key: Optional[str] = Field(default=None, min_length=4, max_length=512)
    count_default: Optional[int] = Field(default=None, ge=1, le=20)
    timeout_seconds: Optional[int] = Field(default=None, ge=1, le=120)
    freshness: Optional[str] = None
    is_active: Optional[bool] = None
    priority: Optional[int] = Field(default=None, ge=0)

    @field_validator("freshness")
    @classmethod
    def _freshness_ok(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in _ALLOWED_FRESHNESS:
            raise ValueError(f"freshness must be one of {sorted(_ALLOWED_FRESHNESS)} or null")
        return v


def _container(session: AsyncSession):
    return {"providers": WebSearchProviderRepositoryImpl(session)}


def _to_dict(c: WebSearchProviderConfig, cipher: ApiKeyCipher) -> dict[str, Any]:
    try:
        plain = cipher.decrypt(c.api_key_ciphertext)
    except SecurityError:
        plain = "*" * 8
    last = c.last_connected_at.isoformat() if c.last_connected_at else None
    return {
        "id": str(c.id),
        "display_name": c.display_name,
        "preset_key": c.preset_key,
        "base_url": c.base_url,
        "count_default": c.count_default,
        "timeout_seconds": c.timeout_seconds,
        "freshness": c.freshness,
        "is_active": c.is_active,
        "priority": c.priority,
        "last_connected_at": last,
        "api_key_masked": cipher.masked(plain),
    }


@router.get("/presets")
async def list_presets():
    return {
        "data": [
            {"key": k, "base_url": v.default_base_url, "display_name": v.display_name, "description": v.description_zh}
            for k, v in PRESETS.items()
        ]
    }


@router.get("")
async def list_providers(only_active: bool = False, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    rows = await deps["providers"].list(only_active=only_active)
    cipher = ApiKeyCipher()
    return {"data": [_to_dict(c, cipher) for c in rows]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_provider(body: CreateProviderBody, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    handler = CreateWebSearchProviderHandler(repo=deps["providers"])
    cmd = CreateWebSearchProviderCommand(
        display_name=body.display_name,
        preset_key=body.preset_key,
        base_url=str(body.base_url) if body.base_url else "",
        api_key=body.api_key,
        count_default=body.count_default,
        timeout_seconds=body.timeout_seconds,
        freshness=body.freshness,
        is_active=body.is_active,
        priority=body.priority,
    )
    config = await handler.execute(cmd)
    return {"data": _to_dict(config, ApiKeyCipher())}


@router.get("/{provider_id}")
async def get_provider(provider_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    c = await deps["providers"].get(provider_id)
    if c is None:
        raise NotFoundError("provider not found")
    return {"data": _to_dict(c, ApiKeyCipher())}


@router.patch("/{provider_id}")
async def update_provider(
    provider_id: uuid.UUID,
    body: UpdateProviderBody,
    session: AsyncSession = Depends(get_session),
):
    deps = _container(session)
    c = await deps["providers"].get(provider_id)
    if c is None:
        raise NotFoundError("provider not found")
    cipher = ApiKeyCipher()
    if body.display_name is not None:
        c.display_name = body.display_name
    if body.base_url is not None:
        c.base_url = str(body.base_url)
    if body.api_key is not None:
        c.api_key_ciphertext = cipher.encrypt(body.api_key)
    if body.count_default is not None:
        c.count_default = body.count_default
    if body.timeout_seconds is not None:
        c.timeout_seconds = body.timeout_seconds
    if body.freshness is not None:
        c.freshness = body.freshness
    if body.is_active is not None:
        c.is_active = body.is_active
    if body.priority is not None:
        c.priority = body.priority
    await deps["providers"].update(c)
    return {"data": _to_dict(c, cipher)}


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(provider_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    c = await deps["providers"].get(provider_id)
    if c is None:
        raise NotFoundError("provider not found")
    from sqlalchemy import delete as sa_delete

    from app.infrastructure.db.models import WebSearchProviderConfigORM

    await session.execute(
        sa_delete(WebSearchProviderConfigORM).where(WebSearchProviderConfigORM.id == provider_id)
    )
    return {}


@router.post("/{provider_id}/test")
async def test_connectivity(provider_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    handler = TestWebSearchConnectionHandler(repo=deps["providers"])
    result = await handler.execute(TestWebSearchConnectionCommand(config_id=provider_id))
    return {
        "data": {
            "ok": result.ok,
            "message": result.message,
            "code": result.code,
            "elapsed_ms": result.elapsed_ms,
        }
    }
