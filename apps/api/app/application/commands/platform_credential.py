"""Platform credential commands.

Mirrors ``app/application/commands/web_search_provider.py``: Create / Update
persist an encrypted credential. ``app_secret`` is plaintext on the command,
encrypted inside the handler (never stored nor logged in plaintext). No
TestConnection command here — 微信连通性测试 = 换 access_token, 依赖 Phase 1
的 ``wechat_client``; Phase 0 先只做 CRUD, 连通性测试随 Phase 1 补。
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass

from app.domain.publishing.platform_credential import PlatformCredential
from app.domain.shared.errors import NotFoundError
from app.infrastructure.security.api_key_cipher import ApiKeyCipher

logger = logging.getLogger(__name__)


@dataclass
class CreatePlatformCredentialCommand:
    """Input to :class:`CreatePlatformCredentialHandler`.

    ``app_secret`` is plaintext — encrypted inside the handler. Validation
    lives in the domain entity (``PlatformCredential.__post_init__``).
    """

    platform: str  # "wechat"
    app_id: str
    app_secret: str
    is_active: bool = True


class CreatePlatformCredentialHandler:
    __test__ = False

    def __init__(self, *, repo, cipher: ApiKeyCipher | None = None) -> None:
        self._repo = repo
        self._cipher = cipher or ApiKeyCipher()

    async def execute(self, cmd: CreatePlatformCredentialCommand) -> PlatformCredential:
        credential = PlatformCredential(
            platform=cmd.platform,
            app_id=cmd.app_id,
            app_secret_ciphertext=self._cipher.encrypt(cmd.app_secret),
            is_active=cmd.is_active,
        )
        await self._repo.add(credential)
        logger.info(
            "platform_credential created: id=%s platform=%s app_id=%s",
            credential.id,
            credential.platform,
            credential.app_id,
        )
        return credential


@dataclass
class UpdatePlatformCredentialCommand:
    credential_id: uuid.UUID
    app_id: str | None = None
    app_secret: str | None = None  # None = 不改; 非空 = 重新加密
    is_active: bool | None = None


class UpdatePlatformCredentialHandler:
    __test__ = False

    def __init__(self, *, repo, cipher: ApiKeyCipher | None = None) -> None:
        self._repo = repo
        self._cipher = cipher or ApiKeyCipher()

    async def execute(self, cmd: UpdatePlatformCredentialCommand) -> PlatformCredential:
        credential = await self._repo.get(cmd.credential_id)
        if credential is None:
            raise NotFoundError(f"platform_credential {cmd.credential_id} not found")
        if cmd.app_id is not None:
            credential.app_id = cmd.app_id
        if cmd.app_secret is not None:
            credential.app_secret_ciphertext = self._cipher.encrypt(cmd.app_secret)
        if cmd.is_active is not None:
            credential.is_active = cmd.is_active
        await self._repo.update(credential)
        return credential


__all__ = [
    "CreatePlatformCredentialCommand",
    "CreatePlatformCredentialHandler",
    "UpdatePlatformCredentialCommand",
    "UpdatePlatformCredentialHandler",
]
