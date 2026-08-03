"""LLM provider HTTP routes (US6). 一模态一配置 (migration 0023).

A config row = one modality (TEXT/IMAGE/VIDEO/AUDIO). Same account multi-
modality = multiple rows (api_key repeated). ``settings`` carries modality-
specific config; ``models`` is a list of same-modality model names;
``model_name`` is the default. API keys are never returned in plaintext.
"""
from __future__ import annotations

import uuid
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, HttpUrl, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import NotFoundError, SecurityError
from app.infrastructure.db.session import get_session
from app.infrastructure.security.api_key_cipher import ApiKeyCipher
from app.infrastructure.security.url_guard import UrlSafetyGuard

from app.adapters.persistence.llm_repository import LlmProviderRepositoryImpl
from app.adapters.llm.presets import PRESETS
from app.application.commands.llm_provider import (
    CreateProviderConfigCommand,
    CreateProviderConfigHandler,
    TestConnectionCommand,
    TestConnectionHandler,
)


router = APIRouter()

Modality = Literal["TEXT", "IMAGE", "VIDEO", "AUDIO"]


# -------- pydantic models --------

class CreateProviderBody(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)
    preset_key: Optional[str] = "MINIMAX"  # MINIMAX / GLM / CUSTOM
    modality: Modality = "TEXT"
    base_url: HttpUrl
    api_key: str = Field(min_length=8, max_length=512)
    model_name: str = Field(min_length=1, max_length=120)  # default model
    # Same-modality model names. model_name above should be one of these.
    models: list[str] = Field(default_factory=list)
    # Modality-specific config (TEXT: temperature/max_tokens/thinking_enabled/
    # timeout_seconds; IMAGE: aspect_ratio/response_format/n).
    settings: dict = Field(default_factory=dict)
    allow_private_network: bool = False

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
    models: Optional[list[str]] = None
    settings: Optional[dict] = None
    allow_private_network: Optional[bool] = None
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
        "modality": p.modality,
        "base_url": p.base_url,
        "model_name": p.model_name,
        "models": list(p.models),
        "settings": dict(p.settings),
        "allow_private_network": p.allow_private_network,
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
    modality: Optional[str] = None,
    session: AsyncSession = Depends(get_session),
):
    deps = _container(session)
    rows = await deps["providers"].list(only_active=only_active)
    if modality:
        rows = [r for r in rows if r.modality == modality]
    cipher = ApiKeyCipher()
    return {"data": [_to_dict(p, cipher) for p in rows]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_provider(body: CreateProviderBody, session: AsyncSession = Depends(get_session)):
    deps = _container(session)
    handler = CreateProviderConfigHandler(repo=deps["providers"])
    cmd = CreateProviderConfigCommand(
        display_name=body.display_name,
        preset_key=body.preset_key,
        modality=body.modality,
        base_url=str(body.base_url),
        api_key=body.api_key,
        model_name=body.model_name,
        models=list(body.models),
        settings=dict(body.settings),
        allow_private_network=body.allow_private_network,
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
    if body.models is not None:
        config.models = list(body.models)
    if body.settings is not None:
        config.settings = dict(body.settings)
    if body.allow_private_network is not None:
        config.allow_private_network = body.allow_private_network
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
