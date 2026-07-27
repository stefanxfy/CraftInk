"""Web search provider commands.

Mirrors ``app/application/commands/llm_provider.py``: Create persists an
encrypted config; TestConnection probes one saved provider via its adapter and
stamps ``last_connected_at`` on success. Lifted out of the route layer so the
logic is transport-agnostic + unit-testable.
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from app.adapters.websearch.error_translate import WebSearchError
from app.adapters.websearch.factory import WebSearchAdapterFactory
from app.domain.shared.errors import NotFoundError
from app.domain.websearch.search_provider_config import WebSearchProviderConfig
from app.infrastructure.security.api_key_cipher import ApiKeyCipher

logger = logging.getLogger(__name__)


@dataclass
class ConnectionProbeResult:
    """Outcome of a single-provider connectivity probe."""

    ok: bool
    message: str
    code: str
    elapsed_ms: int


@dataclass
class CreateWebSearchProviderCommand:
    """Input to :class:`CreateWebSearchProviderHandler`.

    ``api_key`` is plaintext — encrypted inside the handler. Validation lives
    in the domain entity (``WebSearchProviderConfig.__post_init__``).
    """

    display_name: str
    preset_key: Optional[str]  # BOCHA / TAVILY
    base_url: str
    api_key: str
    count_default: int = 8
    timeout_seconds: int = 30
    freshness: Optional[str] = None
    is_active: bool = True
    priority: int = 0


class CreateWebSearchProviderHandler:
    __test__ = False

    def __init__(self, *, repo, cipher: ApiKeyCipher | None = None) -> None:
        self._repo = repo
        self._cipher = cipher or ApiKeyCipher()

    async def execute(self, cmd: CreateWebSearchProviderCommand) -> WebSearchProviderConfig:
        config = WebSearchProviderConfig(
            display_name=cmd.display_name,
            preset_key=cmd.preset_key,
            base_url=cmd.base_url,
            api_key_ciphertext=self._cipher.encrypt(cmd.api_key),
            count_default=cmd.count_default,
            timeout_seconds=cmd.timeout_seconds,
            freshness=cmd.freshness,
            is_active=cmd.is_active,
            priority=cmd.priority,
        )
        await self._repo.add(config)
        logger.info(
            "web_search_provider created: id=%s name=%s preset=%s priority=%s",
            config.id, config.display_name, config.preset_key, config.priority,
        )
        return config


@dataclass
class TestWebSearchConnectionCommand:
    config_id: uuid.UUID

    __test__ = False


class TestWebSearchConnectionHandler:
    """Probe a saved provider with a 1-result search and stamp
    ``last_connected_at`` on success."""

    __test__ = False

    def __init__(
        self,
        *,
        repo,
        factory: WebSearchAdapterFactory | None = None,
        cipher: ApiKeyCipher | None = None,
    ) -> None:
        self._repo = repo
        self._cipher = cipher or ApiKeyCipher()
        self._factory = factory or WebSearchAdapterFactory(cipher=self._cipher)

    async def execute(self, cmd: TestWebSearchConnectionCommand) -> ConnectionProbeResult:
        config = await self._repo.get(cmd.config_id)
        if config is None:
            raise NotFoundError(f"web_search_provider {cmd.config_id} not found")
        adapter = self._factory.build(config)
        start = time.monotonic()
        try:
            await adapter.search("connection test", count=1)
            ok, message, code = True, "ok", "OK"
        except WebSearchError as exc:
            ok, message, code = False, str(exc)[:300], exc.code
        elapsed_ms = int((time.monotonic() - start) * 1000)
        if ok:
            config.last_connected_at = datetime.now(timezone.utc)
            await self._repo.update(config)
        return ConnectionProbeResult(ok=ok, message=message, code=code, elapsed_ms=elapsed_ms)


__all__ = [
    "ConnectionProbeResult",
    "CreateWebSearchProviderCommand",
    "CreateWebSearchProviderHandler",
    "TestWebSearchConnectionCommand",
    "TestWebSearchConnectionHandler",
]
