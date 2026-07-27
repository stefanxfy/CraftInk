"""Unit tests for web search provider commands (Create + TestConnection)."""
from __future__ import annotations

import base64
import uuid as _uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.adapters.websearch.error_translate import WebSearchError
from app.application.commands.web_search_provider import (
    CreateWebSearchProviderCommand,
    CreateWebSearchProviderHandler,
    TestWebSearchConnectionCommand,
    TestWebSearchConnectionHandler,
)
from app.application.ports.web_search import WebSearchResult
from app.domain.shared.errors import NotFoundError
from app.domain.websearch.search_provider_config import WebSearchProviderConfig
from app.infrastructure.security.api_key_cipher import ApiKeyCipher

_KEK = base64.b64encode(b"k" * 32).decode()


class _FakeRepo:
    def __init__(self):
        self.added = []
        self.updated = []
        self._store = {}

    async def add(self, c):
        self.added.append(c)
        self._store[c.id] = c

    async def update(self, c):
        self.updated.append(c)
        self._store[c.id] = c

    async def get(self, cid):
        return self._store.get(cid)


class _FakeFactory:
    def __init__(self, adapter):
        self._adapter = adapter

    def build(self, cfg):
        return self._adapter


@pytest.mark.asyncio
async def test_create_encrypts_and_persists():
    cipher = ApiKeyCipher(kek_b64=_KEK)
    repo = _FakeRepo()
    h = CreateWebSearchProviderHandler(repo=repo, cipher=cipher)
    cmd = CreateWebSearchProviderCommand(
        display_name="b", preset_key="BOCHA",
        base_url="https://api.bochaai.com", api_key="sk-secret",
    )
    cfg = await h.execute(cmd)
    assert cfg.preset_key == "BOCHA"
    assert cfg.api_key_ciphertext != "sk-secret"
    assert cipher.decrypt(cfg.api_key_ciphertext) == "sk-secret"
    assert repo.added == [cfg]


@pytest.mark.asyncio
async def test_testconnection_ok_stamps_last_connected():
    cipher = ApiKeyCipher(kek_b64=_KEK)
    repo = _FakeRepo()
    cfg = WebSearchProviderConfig(
        display_name="b", preset_key="BOCHA", base_url="https://api.bochaai.com",
        api_key_ciphertext=cipher.encrypt("sk"),
    )
    repo._store[cfg.id] = cfg
    adapter = MagicMock()
    adapter.search = AsyncMock(return_value=[WebSearchResult(title="t", url="https://t", snippet="s")])
    h = TestWebSearchConnectionHandler(repo=repo, factory=_FakeFactory(adapter), cipher=cipher)
    res = await h.execute(TestWebSearchConnectionCommand(config_id=cfg.id))
    assert res.ok and res.code == "OK"
    assert cfg.last_connected_at is not None
    assert repo.updated  # stamp persisted


@pytest.mark.asyncio
async def test_testconnection_fail_no_stamp():
    cipher = ApiKeyCipher(kek_b64=_KEK)
    repo = _FakeRepo()
    cfg = WebSearchProviderConfig(
        display_name="b", preset_key="BOCHA", base_url="https://x",
        api_key_ciphertext=cipher.encrypt("sk"),
    )
    repo._store[cfg.id] = cfg
    adapter = MagicMock()
    adapter.search = AsyncMock(
        side_effect=WebSearchError("auth", code="AUTH_FAILED", retriable=False)
    )
    h = TestWebSearchConnectionHandler(repo=repo, factory=_FakeFactory(adapter), cipher=cipher)
    res = await h.execute(TestWebSearchConnectionCommand(config_id=cfg.id))
    assert not res.ok and res.code == "AUTH_FAILED"
    assert cfg.last_connected_at is None
    assert not repo.updated


@pytest.mark.asyncio
async def test_testconnection_not_found():
    h = TestWebSearchConnectionHandler(
        repo=_FakeRepo(), factory=_FakeFactory(MagicMock()),
        cipher=ApiKeyCipher(kek_b64=_KEK),
    )
    with pytest.raises(NotFoundError):
        await h.execute(TestWebSearchConnectionCommand(config_id=_uuid.uuid4()))
