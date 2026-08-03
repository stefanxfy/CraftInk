"""Platform credential HTTP routes.

Mirrors ``routes/web_search_providers.py``: CRUD. ``app_secret`` is NEVER
returned in plaintext — only ``cipher.masked(...)``. 本期仅 ``wechat`` 平台
(知乎/小红书 UI 占位, 后端拒绝创建).
"""
from __future__ import annotations

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence.platform_credential_repository import (
    PlatformCredentialRepositoryImpl,
)
from app.application.commands.platform_credential import (
    CreatePlatformCredentialCommand,
    CreatePlatformCredentialHandler,
    UpdatePlatformCredentialCommand,
    UpdatePlatformCredentialHandler,
)
from app.domain.publishing.platform_credential import PlatformCredential
from app.domain.shared.errors import NotFoundError, SecurityError
from app.infrastructure.db.session import get_session
from app.infrastructure.security.api_key_cipher import ApiKeyCipher

router = APIRouter()

_ALLOWED_PLATFORMS = {"wechat"}


class CreateCredentialBody(BaseModel):
    platform: str = "wechat"
    app_id: str = Field(min_length=1, max_length=128)
    app_secret: str = Field(min_length=4, max_length=512)
    is_active: bool = True

    @field_validator("platform")
    @classmethod
    def _platform_ok(cls, v: str) -> str:
        if v not in _ALLOWED_PLATFORMS:
            raise ValueError(f"platform must be one of {sorted(_ALLOWED_PLATFORMS)}")
        return v


class UpdateCredentialBody(BaseModel):
    app_id: Optional[str] = Field(default=None, min_length=1, max_length=128)
    app_secret: Optional[str] = Field(default=None, min_length=4, max_length=512)
    is_active: Optional[bool] = None


def _container(session: AsyncSession):
    return {"credentials": PlatformCredentialRepositoryImpl(session)}


def _to_dict(c: PlatformCredential, cipher: ApiKeyCipher) -> dict[str, Any]:
    try:
        plain = cipher.decrypt(c.app_secret_ciphertext)
    except SecurityError:
        plain = "*" * 8
    return {
        "id": str(c.id),
        "platform": c.platform,
        "app_id": c.app_id,
        "is_active": c.is_active,
        "app_secret_masked": cipher.masked(plain),
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


@router.get("")
async def list_credentials(
    only_active: bool = False, session: AsyncSession = Depends(get_session)
):
    deps = _container(session)
    rows = await deps["credentials"].list(only_active=only_active)
    cipher = ApiKeyCipher()
    return {"data": [_to_dict(c, cipher) for c in rows]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_credential(
    body: CreateCredentialBody, session: AsyncSession = Depends(get_session)
):
    deps = _container(session)
    handler = CreatePlatformCredentialHandler(repo=deps["credentials"])
    cmd = CreatePlatformCredentialCommand(
        platform=body.platform,
        app_id=body.app_id,
        app_secret=body.app_secret,
        is_active=body.is_active,
    )
    credential = await handler.execute(cmd)
    return {"data": _to_dict(credential, ApiKeyCipher())}


@router.get("/{credential_id}")
async def get_credential(
    credential_id: uuid.UUID, session: AsyncSession = Depends(get_session)
):
    deps = _container(session)
    c = await deps["credentials"].get(credential_id)
    if c is None:
        raise NotFoundError("platform credential not found")
    return {"data": _to_dict(c, ApiKeyCipher())}


@router.patch("/{credential_id}")
async def update_credential(
    credential_id: uuid.UUID,
    body: UpdateCredentialBody,
    session: AsyncSession = Depends(get_session),
):
    deps = _container(session)
    handler = UpdatePlatformCredentialHandler(repo=deps["credentials"])
    credential = await handler.execute(
        UpdatePlatformCredentialCommand(
            credential_id=credential_id,
            app_id=body.app_id,
            app_secret=body.app_secret,
            is_active=body.is_active,
        )
    )
    return {"data": _to_dict(credential, ApiKeyCipher())}


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_credential(
    credential_id: uuid.UUID, session: AsyncSession = Depends(get_session)
):
    deps = _container(session)
    c = await deps["credentials"].get(credential_id)
    if c is None:
        raise NotFoundError("platform credential not found")
    from sqlalchemy import delete as sa_delete

    from app.infrastructure.db.models import PlatformCredentialORM

    await session.execute(
        sa_delete(PlatformCredentialORM).where(
            PlatformCredentialORM.id == credential_id
        )
    )
    return {}
