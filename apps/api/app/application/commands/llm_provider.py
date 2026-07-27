"""LLM provider commands (T138 / US6 / FR-022a / FR-022b).

The HTTP route layer (``routes/llm_providers.py``) used to inline the
create / update / test logic. We lift the create + test bodies here so the
orchestration layer is transport-agnostic and unit-testable without
spinning up FastAPI.

Commands follow the existing :mod:`app.application.commands` pattern:
    * dataclass for the input (immutable)
    * Handler class with DI'd repos / services via the constructor
    * ``handle(...)`` / ``execute(...)`` is the entrypoint

The route layer keeps the *envelope* (``{"data": ...}``) and *status
codes*; the command returns plain dataclasses that the route serializes.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from app.adapters.llm.connectivity import ConnectivityResult, ConnectivityTester
from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import NotFoundError, ValidationError
from app.infrastructure.security.api_key_cipher import ApiKeyCipher

logger = logging.getLogger(__name__)


# ---------- Create ----------


@dataclass
class CreateProviderConfigCommand:
    """Input to :class:`CreateProviderConfigHandler`.

    All fields are the wire-format inputs *before* encryption / coercion.
    Validation lives in the domain entity (``LlmProviderConfig.__post_init__``).
    """

    display_name: str
    preset_key: Optional[str]  # MINIMAX / GLM / CUSTOM / None
    base_url: str
    api_key: str  # plaintext — encrypted inside the handler
    model_name: str
    temperature: float = 0.7
    max_tokens: int = 2048
    timeout_seconds: int = 60
    allow_private_network: bool = False
    # GLM-family thinking toggle. Default ON: reasoning models are
    # designed around CoT; non-reasoning models should set False.
    thinking_enabled: bool = True


class CreateProviderConfigHandler:
    """Persist a new LLM provider config (T138a / FR-022a)."""

    def __init__(self, *, repo, cipher: ApiKeyCipher | None = None) -> None:
        self._repo = repo
        self._cipher = cipher or ApiKeyCipher()

    async def execute(self, cmd: CreateProviderConfigCommand) -> LlmProviderConfig:
        ciphertext = self._cipher.encrypt(cmd.api_key)
        config = LlmProviderConfig(
            display_name=cmd.display_name,
            preset_key=cmd.preset_key,
            base_url=cmd.base_url,
            api_key_ciphertext=ciphertext,
            model_name=cmd.model_name,
            temperature=cmd.temperature,
            max_tokens=cmd.max_tokens,
            timeout_seconds=cmd.timeout_seconds,
            allow_private_network=cmd.allow_private_network,
            thinking_enabled=cmd.thinking_enabled,
            is_active=True,
        )
        await self._repo.add(config)
        logger.info(
            "llm_provider_config created: id=%s name=%s preset=%s",
            config.id,
            config.display_name,
            config.preset_key,
        )
        return config


# ---------- Test connection ----------


@dataclass
class TestConnectionCommand:
    """Input to :class:`TestConnectionHandler`.

    Pass the persisted config_id; the handler re-loads the latest row so a
    concurrent ``update`` is picked up. ``tester`` is injectable for unit
    tests (T129).

    ``__test__ = False`` keeps pytest from collecting this as a test class.
    """

    config_id: uuid.UUID

    __test__ = False


class TestConnectionHandler:
    """Probe a saved provider and stamp ``last_connected_at`` on success (T138b)."""

    __test__ = False  # not a pytest test class

    def __init__(
        self,
        *,
        repo,
        tester: ConnectivityTester | None = None,
        cipher: ApiKeyCipher | None = None,
    ) -> None:
        self._repo = repo
        self._tester = tester or ConnectivityTester()
        self._cipher = cipher or ApiKeyCipher()

    async def execute(self, cmd: TestConnectionCommand) -> ConnectivityResult:
        config = await self._repo.get(cmd.config_id)
        if config is None:
            raise NotFoundError(f"llm_provider_config {cmd.config_id} not found")
        result = await self._tester.test_config(config)
        if result.ok:
            config.last_connected_at = datetime.now(timezone.utc).isoformat()
            await self._repo.update(config)
        return result


__all__ = [
    "CreateProviderConfigCommand",
    "CreateProviderConfigHandler",
    "TestConnectionCommand",
    "TestConnectionHandler",
]