"""Unit tests for :class:`ConnectivityTester` (T129 / US6 / FR-022b / FR-023).

We exercise the URL safety + provider ping paths via a stub provider
(monkeypatched into the factory). The real ``OpenAiCompatibleProvider`` is
not used because we don't want to open sockets in unit tests.

Covers:
- Loopback / private IP / loopback host → ``URL_NOT_ALLOWED`` (no I/O).
- ``allow_private_network=True`` bypasses the SSRF guard for the
  legitimate use case (e.g. a local Ollama).
- Auth failure from upstream → code ``AUTH_FAILED`` propagates.
- Timeout → ``TIMEOUT`` + elapsed_ms sane.
- Happy path → ``OK`` + ``last_connected_at`` stamped (covered via the
  :class:`TestConnectionHandler`).
- Network failure → ``PROVIDER_UNREACHABLE``.

Deferred to batch pytest run: live execution.
"""
from __future__ import annotations

import asyncio
import base64
import os
import uuid
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.adapters.llm.error_translate import ProviderError
from app.adapters.llm.connectivity import ConnectivityTester
from app.adapters.llm.factory import LlmProviderFactory
from app.application.commands.llm_provider import (
    CreateProviderConfigCommand,
    CreateProviderConfigHandler,
    TestConnectionCommand,
    TestConnectionHandler,
)
from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import NotFoundError
from app.infrastructure.security.api_key_cipher import ApiKeyCipher


# ------------------------------------------------------------------
# Test doubles
# ------------------------------------------------------------------


@dataclass
class _ScriptedPing:
    """A minimal stand-in for a langchain chat model: ``bind()`` returns
    self and ``ainvoke()`` runs a pre-scripted sequence of behaviors."""

    script: list[Any]

    def bind(self, **kwargs):  # noqa: ARG002 — max_tokens etc. ignored by the stub
        return self

    async def ainvoke(self, messages, **kwargs):  # noqa: ARG002
        if not self.script:
            return None
        action = self.script.pop(0)
        if isinstance(action, Exception):
            raise action
        return None


class _FakeFactory:
    """Drop-in replacement for ``LlmProviderFactory`` that hands out a
    scripted stub chat model. ``last_config`` captures the LlmProviderConfig
    that was passed in so tests can assert on it."""

    def __init__(self, model):
        self._model = model
        self.last_config: LlmProviderConfig | None = None

    def build_chat_model(self, config: LlmProviderConfig, *, skip_http_log: bool = False):
        # ``skip_http_log`` is a real kwarg on the production factory
        # — accept and ignore here so the fake mirrors the live API.
        self.last_config = config
        return self._model


@pytest.fixture
def cipher() -> ApiKeyCipher:
    return ApiKeyCipher(kek_b64=base64.b64encode(os.urandom(32)).decode("ascii"))


@pytest.fixture
def config(cipher: ApiKeyCipher) -> LlmProviderConfig:
    return LlmProviderConfig(
        id=uuid.uuid4(),
        display_name="Probe target",
        preset_key=None,
        base_url="https://api.example.com/v1",
        api_key_ciphertext=cipher.encrypt("sk-test"),
        model_name="example-7b",
        temperature=0.7,
        max_tokens=2048,
        timeout_seconds=60,
        allow_private_network=False,
        is_active=True,
    )


# ------------------------------------------------------------------
# URL safety — runs BEFORE any I/O
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_loopback_host_returns_url_not_allowed(cipher: ApiKeyCipher) -> None:
    config = LlmProviderConfig(
        id=uuid.uuid4(), display_name="bad",
        preset_key=None,
        base_url="http://localhost:11434/v1",
        api_key_ciphertext=cipher.encrypt("sk-x"),
        model_name="llama3",
        temperature=0.7, max_tokens=2048, timeout_seconds=60,
        allow_private_network=False, is_active=True,
    )
    fake = _FakeFactory(_ScriptedPing([]))
    tester = ConnectivityTester(factory=fake, url_guard=_NoopGuard.__class__()) if False else ConnectivityTester(factory=fake)  # use real guard
    result = await tester.test_config(config)
    assert not result.ok
    assert result.code == "URL_NOT_ALLOWED"
    assert fake.last_config is None  # factory never called → no I/O


@pytest.mark.asyncio
async def test_private_ip_returns_url_not_allowed(cipher: ApiKeyCipher) -> None:
    config = LlmProviderConfig(
        id=uuid.uuid4(), display_name="bad",
        preset_key=None,
        base_url="http://10.0.0.5:8000/v1",
        api_key_ciphertext=cipher.encrypt("sk-x"),
        model_name="m",
        temperature=0.7, max_tokens=2048, timeout_seconds=60,
        allow_private_network=False, is_active=True,
    )
    fake = _FakeFactory(_ScriptedPing([]))
    tester = ConnectivityTester(factory=fake)
    result = await tester.test_config(config)
    assert result.code == "URL_NOT_ALLOWED"


@pytest.mark.asyncio
async def test_allow_private_network_bypasses_loopback_guard(cipher: ApiKeyCipher) -> None:
    config = LlmProviderConfig(
        id=uuid.uuid4(), display_name="ok",
        preset_key=None,
        base_url="http://10.0.0.5:8000/v1",
        api_key_ciphertext=cipher.encrypt("sk-x"),
        model_name="m",
        temperature=0.7, max_tokens=2048, timeout_seconds=60,
        allow_private_network=True, is_active=True,
    )
    fake = _FakeFactory(_ScriptedPing([]))
    tester = ConnectivityTester(factory=fake)
    result = await tester.test_config(config)
    assert result.ok
    assert result.code == "OK"
    assert fake.last_config is not None
    assert fake.last_config.base_url == "http://10.0.0.5:8000/v1"


# ------------------------------------------------------------------
# Provider-side errors
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_failed_propagates(cipher: ApiKeyCipher) -> None:
    config = LlmProviderConfig(
        id=uuid.uuid4(), display_name="t", preset_key=None,
        base_url="https://api.example.com/v1",
        api_key_ciphertext=cipher.encrypt("sk-wrong"),
        model_name="m", temperature=0.7, max_tokens=2048,
        timeout_seconds=60, allow_private_network=False, is_active=True,
    )
    fake = _FakeFactory(_ScriptedPing([ProviderError("401 bad key", code="AUTH_FAILED")]))
    tester = ConnectivityTester(factory=fake)
    result = await tester.test_config(config)
    assert not result.ok
    assert result.code == "AUTH_FAILED"


@pytest.mark.asyncio
async def test_timeout_returns_timeout_code(cipher: ApiKeyCipher) -> None:
    config = LlmProviderConfig(
        id=uuid.uuid4(), display_name="t", preset_key=None,
        base_url="https://api.example.com/v1",
        api_key_ciphertext=cipher.encrypt("sk-x"),
        model_name="m", temperature=0.7, max_tokens=2048,
        timeout_seconds=1, allow_private_network=False, is_active=True,
    )

    class _SlowPing:
        def bind(self, **kwargs):  # noqa: ARG002
            return self

        async def ainvoke(self, messages, **kwargs):  # noqa: ARG002
            await asyncio.sleep(10)

    tester = ConnectivityTester(factory=_FakeFactory(_SlowPing()))
    result = await tester.test_config(config)
    assert not result.ok
    assert result.code == "TIMEOUT"


@pytest.mark.asyncio
async def test_unknown_exception_becomes_provider_unreachable(cipher: ApiKeyCipher) -> None:
    config = LlmProviderConfig(
        id=uuid.uuid4(), display_name="t", preset_key=None,
        base_url="https://api.example.com/v1",
        api_key_ciphertext=cipher.encrypt("sk-x"),
        model_name="m", temperature=0.7, max_tokens=2048,
        timeout_seconds=60, allow_private_network=False, is_active=True,
    )
    fake = _FakeFactory(_ScriptedPing([RuntimeError("DNS exploded")]))
    tester = ConnectivityTester(factory=fake)
    result = await tester.test_config(config)
    assert not result.ok
    assert result.code == "PROVIDER_UNREACHABLE"


@pytest.mark.asyncio
async def test_happy_path_returns_ok(cipher: ApiKeyCipher) -> None:
    config = LlmProviderConfig(
        id=uuid.uuid4(), display_name="t", preset_key=None,
        base_url="https://api.example.com/v1",
        api_key_ciphertext=cipher.encrypt("sk-good"),
        model_name="m", temperature=0.7, max_tokens=2048,
        timeout_seconds=60, allow_private_network=False, is_active=True,
    )
    fake = _FakeFactory(_ScriptedPing([]))
    tester = ConnectivityTester(factory=fake)
    result = await tester.test_config(config)
    assert result.ok
    assert result.code == "OK"
    assert result.elapsed_ms >= 0


# ------------------------------------------------------------------
# Handler-level: last_connected_at stamping
# ------------------------------------------------------------------


class _FakeRepo:
    def __init__(self, config: LlmProviderConfig | None):
        self._config = config
        self.update_calls = 0

    async def get(self, config_id):
        if self._config is None:
            return None
        return self._config if config_id == self._config.id else None

    async def update(self, config):
        self.update_calls += 1


@pytest.mark.asyncio
async def test_handler_stamps_last_connected_at_on_success(cipher: ApiKeyCipher) -> None:
    cfg = LlmProviderConfig(
        id=uuid.uuid4(), display_name="t", preset_key=None,
        base_url="https://api.example.com/v1",
        api_key_ciphertext=cipher.encrypt("sk-good"),
        model_name="m", temperature=0.7, max_tokens=2048,
        timeout_seconds=60, allow_private_network=False, is_active=True,
        last_connected_at=None,
    )
    repo = _FakeRepo(cfg)
    tester = ConnectivityTester(factory=_FakeFactory(_ScriptedPing([])))
    handler = TestConnectionHandler(repo=repo, tester=tester)  # type: ignore[arg-type]
    result = await handler.execute(TestConnectionCommand(config_id=cfg.id))
    assert result.ok
    assert cfg.last_connected_at is not None
    assert repo.update_calls == 1


@pytest.mark.asyncio
async def test_handler_skips_stamp_on_failure(cipher: ApiKeyCipher) -> None:
    cfg = LlmProviderConfig(
        id=uuid.uuid4(), display_name="t", preset_key=None,
        base_url="https://api.example.com/v1",
        api_key_ciphertext=cipher.encrypt("sk-bad"),
        model_name="m", temperature=0.7, max_tokens=2048,
        timeout_seconds=60, allow_private_network=False, is_active=True,
        last_connected_at=None,
    )
    repo = _FakeRepo(cfg)
    tester = ConnectivityTester(factory=_FakeFactory(_ScriptedPing([ProviderError("401", code="AUTH_FAILED")])))
    handler = TestConnectionHandler(repo=repo, tester=tester)  # type: ignore[arg-type]
    result = await handler.execute(TestConnectionCommand(config_id=cfg.id))
    assert not result.ok
    assert cfg.last_connected_at is None
    assert repo.update_calls == 0


@pytest.mark.asyncio
async def test_handler_raises_not_found_for_unknown_id(cipher: ApiKeyCipher) -> None:
    repo = _FakeRepo(None)  # type: ignore[arg-type]
    handler = TestConnectionHandler(repo=repo)
    with pytest.raises(NotFoundError):
        await handler.execute(TestConnectionCommand(config_id=uuid.uuid4()))


# ------------------------------------------------------------------
# Create command — round-trip into the repo
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_command_persists_encrypted_key() -> None:
    class _CapturingRepo:
        def __init__(self):
            self.added: list[LlmProviderConfig] = []

        async def add(self, config: LlmProviderConfig) -> None:
            self.added.append(config)

    repo = _CapturingRepo()
    handler = CreateProviderConfigHandler(repo=repo)
    cmd = CreateProviderConfigCommand(
        display_name="My GLM",
        preset_key="GLM",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        api_key="sk-plaintext-supersecret",
        model_name="glm-4-plus",
        temperature=0.5,
        max_tokens=2048,
        timeout_seconds=60,
        allow_private_network=False,
    )
    out = await handler.execute(cmd)
    assert out.id  # assigned by domain
    assert len(repo.added) == 1
    saved = repo.added[0]
    assert "sk-plaintext-supersecret" not in saved.api_key_ciphertext
    # Ciphertext must decrypt back to plaintext (re-uses the env KEK).
    cipher = ApiKeyCipher()
    assert cipher.decrypt(saved.api_key_ciphertext) == "sk-plaintext-supersecret"