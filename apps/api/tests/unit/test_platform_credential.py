"""Platform credential unit tests — encryption round-trip + domain validation.

Uses a fake in-memory repo (no DB) and the ``fixed_kek_b64`` fixture (conftest)
so the cipher is deterministic + offline. Mirrors the handler-test shape of
``test_application_commands.py`` without needing the async-session DB fixture.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from app.application.commands.platform_credential import (
    CreatePlatformCredentialCommand,
    CreatePlatformCredentialHandler,
    UpdatePlatformCredentialCommand,
    UpdatePlatformCredentialHandler,
)
from app.domain.publishing.platform_credential import PlatformCredential
from app.domain.shared.errors import NotFoundError, ValidationError
from app.infrastructure.security.api_key_cipher import ApiKeyCipher


class _FakeRepo:
    """In-memory PlatformCredential repo for offline handler tests."""

    def __init__(self) -> None:
        self._store: dict[uuid.UUID, PlatformCredential] = {}

    async def add(self, c: PlatformCredential) -> None:
        self._store[c.id] = c

    async def get(self, cid: uuid.UUID):
        return self._store.get(cid)

    async def update(self, c: PlatformCredential) -> None:
        self._store[c.id] = c

    async def get_by_platform(self, platform: str):
        return next(
            (c for c in self._store.values() if c.platform == platform and c.is_active),
            None,
        )

    async def list(self, *, only_active: bool = False):
        return [c for c in self._store.values() if not only_active or c.is_active]


def test_create_encrypts_app_secret_and_roundtrips(fixed_kek_b64):
    cipher = ApiKeyCipher(kek_b64=fixed_kek_b64)
    repo = _FakeRepo()
    handler = CreatePlatformCredentialHandler(repo=repo, cipher=cipher)
    cred = asyncio.run(
        handler.execute(
            CreatePlatformCredentialCommand(
                platform="wechat", app_id="wx123", app_secret="super-secret"
            )
        )
    )
    # 密文与明文不同, 且能解密还原
    assert cred.app_secret_ciphertext != "super-secret"
    assert cipher.decrypt(cred.app_secret_ciphertext) == "super-secret"
    # masked 不泄露完整明文
    assert "super-secret" not in cipher.masked("super-secret")
    assert cred.platform == "wechat"
    assert cred.app_id == "wx123"


def test_update_reencrypts_app_secret(fixed_kek_b64):
    cipher = ApiKeyCipher(kek_b64=fixed_kek_b64)
    repo = _FakeRepo()
    create = CreatePlatformCredentialHandler(repo=repo, cipher=cipher)
    cred = asyncio.run(
        create.execute(
            CreatePlatformCredentialCommand(
                platform="wechat", app_id="wx123", app_secret="old-secret"
            )
        )
    )
    old_ct = cred.app_secret_ciphertext
    upd = UpdatePlatformCredentialHandler(repo=repo, cipher=cipher)
    asyncio.run(
        upd.execute(
            UpdatePlatformCredentialCommand(credential_id=cred.id, app_secret="new-secret")
        )
    )
    refreshed = asyncio.run(repo.get(cred.id))
    assert refreshed.app_secret_ciphertext != old_ct
    assert cipher.decrypt(refreshed.app_secret_ciphertext) == "new-secret"


def test_update_unknown_raises_not_found(fixed_kek_b64):
    cipher = ApiKeyCipher(kek_b64=fixed_kek_b64)
    upd = UpdatePlatformCredentialHandler(repo=_FakeRepo(), cipher=cipher)
    with pytest.raises(NotFoundError):
        asyncio.run(
            upd.execute(
                UpdatePlatformCredentialCommand(credential_id=uuid.uuid4(), app_secret="x")
            )
        )


def test_domain_rejects_unknown_platform():
    # 知乎/小红书本期 UI 占位, 后端拒绝创建
    with pytest.raises(ValidationError):
        PlatformCredential(platform="zhihu", app_id="x", app_secret_ciphertext="y")


def test_domain_requires_app_id_and_secret():
    with pytest.raises(ValidationError):
        PlatformCredential(platform="wechat", app_id="", app_secret_ciphertext="y")
    with pytest.raises(ValidationError):
        PlatformCredential(platform="wechat", app_id="x", app_secret_ciphertext="")
