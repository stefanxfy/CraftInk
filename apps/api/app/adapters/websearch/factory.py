"""WebSearchAdapterFactory — build a WebSearchPort from a stored config.

Mirrors ``LlmProviderFactory.build_chat_model``: decrypts the api key via
``ApiKeyCipher``, then picks the adapter by ``preset_key``. Adding a new vendor
= add a preset (``presets.py``) + an adapter (this package) + a branch here.

Unknown / CUSTOM presets are rejected here (unlike the LLM side's
OpenAI-compatible CUSTOM): every search vendor speaks a different API, so
there's no generic adapter. NB: the domain layer already whitelists
BOCHA/TAVILY, so this branch is a defensive backstop for anything that slips
through — unreachable in normal flow.
"""
from __future__ import annotations

import logging

from app.adapters.websearch.bocha_adapter import BochaWebSearchAdapter
from app.adapters.websearch.presets import PRESETS
from app.adapters.websearch.tavily_adapter import TavilyWebSearchAdapter
from app.application.ports.web_search import WebSearchPort
from app.domain.shared.errors import ValidationError
from app.domain.websearch.search_provider_config import WebSearchProviderConfig
from app.infrastructure.security.api_key_cipher import ApiKeyCipher

logger = logging.getLogger(__name__)


class WebSearchAdapterFactory:
    def __init__(self, cipher: ApiKeyCipher | None = None) -> None:
        self._cipher = cipher or ApiKeyCipher()

    def build(self, config: WebSearchProviderConfig) -> WebSearchPort:
        api_key = self._cipher.decrypt(config.api_key_ciphertext)
        preset = PRESETS.get(config.preset_key) if config.preset_key else None
        # Empty base_url → preset default. Lets a vendor URL change land via a
        # preset update (one place) instead of per-provider edits.
        base_url = config.base_url or (preset.default_base_url if preset else "")
        if not base_url:
            raise ValidationError(
                f"base_url is required (preset_key={config.preset_key} has no default)",
            )
        if config.preset_key == "BOCHA":
            return BochaWebSearchAdapter(
                api_key=api_key,
                base_url=base_url,
                timeout_seconds=config.timeout_seconds,
                freshness=config.freshness,
            )
        if config.preset_key == "TAVILY":
            return TavilyWebSearchAdapter(
                api_key=api_key,
                base_url=base_url,
                count_default=config.count_default,
                timeout_seconds=config.timeout_seconds,
            )
        raise ValidationError(
            f"no web search adapter for preset_key={config.preset_key} "
            "(unknown preset_key; add a preset + adapter in this package)",
        )


__all__ = ["WebSearchAdapterFactory"]
