"""LLM provider HTTP routes (US6).

Supports two preset keys (MINIMAX/GLM) plus CUSTOM. API keys are never
returned in plaintext after creation — only `masked(...)` placeholders.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, HttpUrl, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import NotFoundError, SecurityError
from app.infrastructure.db.session import get_session
from app.infrastructure.security.api_key_cipher import ApiKeyCipher
from app.infrastructure.security.url_guard import UrlSafetyGuard

from app.adapters.persistence.llm_repository import LlmProviderRepositoryImpl
from app.adapters.llm.factory import LlmProviderFactory
from app.adapters.llm.presets import PRESETS
from app.application.commands.llm_provider import (
    CreateProviderConfigCommand,
    CreateProviderConfigHandler,
    TestConnectionCommand,
    TestConnectionHandler,
)


router = APIRouter()


# -------- pydantic models --------

class CreateProviderBody(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)
    preset_key: Optional[str] = "MINIMAX"  # MINIMAX / GLM / CUSTOM
    base_url: HttpUrl
    api_key: str = Field(min_length=8, max_length=512)
    model_name: str = Field(min_length=1, max_length=120)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int = Field(default=2048, ge=8, le=32_768)
    timeout_seconds: int = Field(default=60, ge=1, le=600)
    allow_private_network: bool = False
    # GLM-family thinking toggle (CoT). Default ON; admin flips OFF for
    # non-reasoning models. Mirrors ``LlmProviderConfig.thinking_enabled``
    # + alembic migration 0006. (US6 / FR-022a)
    thinking_enabled: bool = True

    @field_validator("preset_key")
    @classmethod
    def _preset_ok(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in {"MINIMAX", "GLM", "CUSTOM"}:
            raise ValueError("preset_key must be MINIMAX/GLM/CUSTOM")
        return v

    @field_validator("base_url")
    @classmethod
    def _url_safe(cls, v: HttpUrl) -> HttpUrl:
        UrlSafetyGuard().validate(str(v), allow_private_network=False)
        return v


class UpdateProviderBody(BaseModel):
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    base_url: Optional[HttpUrl] = None
    api_key: Optional[str] = Field(default=None, min_length=8, max_length=512)
    model_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(default=None, ge=8, le=32_768)
    timeout_seconds: Optional[int] = Field(default=None, ge=1, le=600)
    allow_private_network: Optional[bool] = None
    thinking_enabled: Optional[bool] = None
    is_active: Optional[bool] = None


# -------- helpers --------

def _container(session: AsyncSession):
    return {"providers": LlmProviderRepositoryImpl(session)}


def _to_dict(p: LlmProviderConfig, cipher: ApiKeyCipher) -> dict[str, Any]:
    try:
        plain = cipher.decrypt(p.api_key_ciphertext)
    except SecurityError:
        plain = "*" * 8
    return {
        "id": str(p.id),
        "display_name": p.display_name,
        "preset_key": p.preset_key,
        "base_url": p.base_url,
        "model_name": p.model_name,
        "temperature": p.temperature,
        "max_tokens": p.max_tokens,
        "timeout_seconds": p.timeout_seconds,
        "allow_private_network": p.allow_private_network,
        "thinking_enabled": p.thinking_enabled,
        "is_active": p.is_active,
        "last_connected_at": p.last_connected_at,
        "api_key_masked": cipher.masked(plain),
    }


# -------- list presets (helper) --------

@router.get("/presets")
async def list_presets():
    return {
        "data": [
            {"key": k, "base_url": v.default_base_url, "default_model": v.default_model_name}
            for k, v in PRESETS.items()
        ]
    }


# -------- providers --------

@router.get("")
async def list_providers(
    only_active: bool = False,
    session: AsyncSession = Depends(get_session),
):
    deps = _container(session)
    rows = await deps["providers"].list(only_active=only_active)
    cipher = ApiKeyCipher()
    return {"data": [_to_dict(p, cipher) for p in rows]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_provider(body: CreateProviderBody, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    handler = CreateProviderConfigHandler(repo=deps["providers"])
    cmd = CreateProviderConfigCommand(
        display_name=body.display_name,
        preset_key=body.preset_key,
        base_url=str(body.base_url),
        api_key=body.api_key,
        model_name=body.model_name,
        temperature=body.temperature,
        max_tokens=body.max_tokens,
        timeout_seconds=body.timeout_seconds,
        allow_private_network=body.allow_private_network,
        thinking_enabled=body.thinking_enabled,
    )
    config = await handler.execute(cmd)
    cipher = ApiKeyCipher()
    return {"data": _to_dict(config, cipher)}


@router.get("/{provider_id}")
async def get_provider(provider_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    config = await deps["providers"].get(provider_id)
    if config is None:
        raise NotFoundError("provider not found")
    cipher = ApiKeyCipher()
    return {"data": _to_dict(config, cipher)}


@router.patch("/{provider_id}")
async def update_provider(
    provider_id: uuid.UUID,
    body: UpdateProviderBody,
    session: AsyncSession = Depends(get_session),
):
    deps = _container(session)
    config = await deps["providers"].get(provider_id)
    if config is None:
        raise NotFoundError("provider not found")
    cipher = ApiKeyCipher()
    if body.display_name is not None:
        config.display_name = body.display_name
    if body.base_url is not None:
        config.base_url = str(body.base_url)
    if body.api_key is not None:
        config.api_key_ciphertext = cipher.encrypt(body.api_key)
    if body.model_name is not None:
        config.model_name = body.model_name
    if body.temperature is not None:
        config.temperature = body.temperature
    if body.max_tokens is not None:
        config.max_tokens = body.max_tokens
    if body.timeout_seconds is not None:
        config.timeout_seconds = body.timeout_seconds
    if body.allow_private_network is not None:
        config.allow_private_network = body.allow_private_network
    if body.thinking_enabled is not None:
        config.thinking_enabled = body.thinking_enabled
    if body.is_active is not None:
        config.is_active = body.is_active
    await deps["providers"].update(config)
    return {"data": _to_dict(config, cipher)}


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(provider_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    config = await deps["providers"].get(provider_id)
    if config is None:
        raise NotFoundError("provider not found")
    # SQLModel doesn't expose delete on the adapter — perform directly via session.
    from sqlalchemy import delete

    from app.infrastructure.db.models import LlmProviderConfigORM

    await session.execute(
        delete(LlmProviderConfigORM).where(LlmProviderConfigORM.id == provider_id)
    )
    return {}


@router.post("/{provider_id}/test")
async def test_connectivity(provider_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    handler = TestConnectionHandler(repo=deps["providers"])
    result = await handler.execute(TestConnectionCommand(config_id=provider_id))
    return {"data": {"ok": result.ok, "message": result.message, "code": result.code, "elapsed_ms": result.elapsed_ms}}
