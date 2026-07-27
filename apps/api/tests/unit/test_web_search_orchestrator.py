"""Unit tests for WebSearchOrchestrator failover logic.

Uses scripted adapters + factory (no network, no DB) to pin the failover
contract: default-wins, retriable-retry-then-cut, non-retriable-cut-now,
all-fail, no-provider, priority ordering.
"""
from __future__ import annotations

import pytest

from app.adapters.websearch.error_translate import WebSearchError
from app.adapters.websearch.orchestrator import WebSearchOrchestrator
from app.application.ports.web_search import WebSearchResult
from app.domain.websearch.search_provider_config import WebSearchProviderConfig

_AUTH = WebSearchError("auth", code="AUTH_FAILED", retriable=False)
_TIMEOUT = WebSearchError("t", code="TIMEOUT", retriable=True)
_HIT_A = [WebSearchResult(title="a", url="https://a.com", snippet="s")]
_HIT_B = [WebSearchResult(title="b", url="https://b.com", snippet="s")]


class _ScriptedAdapter:
    """Replays a list of outcomes per search() call. An outcome is either a
    list[WebSearchResult] (success) or a WebSearchError (raised)."""

    def __init__(self, outcomes):
        self._outcomes = outcomes
        self._i = 0
        self.calls = 0

    async def search(self, query, *, count=None):
        self.calls += 1
        outcome = self._outcomes[min(self._i, len(self._outcomes) - 1)]
        self._i += 1
        if isinstance(outcome, WebSearchError):
            raise outcome
        return outcome


class _ScriptedFactory:
    def __init__(self, by_preset):
        self._map = by_preset
        self.built = []

    def build(self, cfg):
        self.built.append(cfg.preset_key)
        return self._map[cfg.preset_key]


def _cfg(preset, priority=0, active=True):
    return WebSearchProviderConfig(
        display_name=preset, preset_key=preset, base_url="https://x",
        api_key_ciphertext="cipher", priority=priority, is_active=active,
    )


@pytest.mark.asyncio
async def test_default_provider_wins():
    factory = _ScriptedFactory({"BOCHA": _ScriptedAdapter([_HIT_A]), "TAVILY": _ScriptedAdapter([_HIT_B])})
    orch = WebSearchOrchestrator([_cfg("BOCHA", 0), _cfg("TAVILY", 1)], factory)
    res = await orch.search("q")
    assert [r.url for r in res] == ["https://a.com"]
    assert factory.built == ["BOCHA"]


@pytest.mark.asyncio
async def test_priority_orders_failover_chain():
    # TAVILY has lower priority number → tried first.
    factory = _ScriptedFactory({"BOCHA": _ScriptedAdapter([_HIT_A]), "TAVILY": _ScriptedAdapter([_HIT_B])})
    orch = WebSearchOrchestrator([_cfg("BOCHA", 5), _cfg("TAVILY", 0)], factory)
    assert orch.provider_names_in_order == ["TAVILY", "BOCHA"]
    res = await orch.search("q")
    assert res[0].url == "https://b.com"


@pytest.mark.asyncio
async def test_non_retriable_cuts_to_next():
    factory = _ScriptedFactory({"BOCHA": _ScriptedAdapter([_AUTH]), "TAVILY": _ScriptedAdapter([_HIT_B])})
    orch = WebSearchOrchestrator([_cfg("BOCHA", 0), _cfg("TAVILY", 1)], factory)
    res = await orch.search("q")
    assert res[0].url == "https://b.com"
    assert factory.built == ["BOCHA", "TAVILY"]
    # BOCHA's non-retriable error must NOT have been retried.
    assert factory._map["BOCHA"].calls == 1


@pytest.mark.asyncio
async def test_retriable_retries_then_succeeds_in_provider():
    bocha = _ScriptedAdapter([_TIMEOUT, _TIMEOUT, _HIT_A])  # fail twice, succeed third
    factory = _ScriptedFactory({"BOCHA": bocha})
    orch = WebSearchOrchestrator([_cfg("BOCHA", 0)], factory, max_retries_per_provider=2)
    res = await orch.search("q")
    assert res[0].url == "https://a.com"
    assert bocha.calls == 3


@pytest.mark.asyncio
async def test_retriable_exhausted_then_fails_over():
    bocha = _ScriptedAdapter([_TIMEOUT])  # always times out
    tavily = _ScriptedAdapter([_HIT_B])
    factory = _ScriptedFactory({"BOCHA": bocha, "TAVILY": tavily})
    orch = WebSearchOrchestrator([_cfg("BOCHA", 0), _cfg("TAVILY", 1)], factory, max_retries_per_provider=1)
    res = await orch.search("q")
    assert res[0].url == "https://b.com"
    assert bocha.calls == 2  # 1 try + 1 retry, then fail over
    assert factory.built == ["BOCHA", "TAVILY"]


@pytest.mark.asyncio
async def test_all_providers_fail_raises():
    factory = _ScriptedFactory({"BOCHA": _ScriptedAdapter([_AUTH]), "TAVILY": _ScriptedAdapter([_AUTH])})
    orch = WebSearchOrchestrator([_cfg("BOCHA", 0), _cfg("TAVILY", 1)], factory)
    with pytest.raises(WebSearchError) as ei:
        await orch.search("q")
    assert ei.value.code == "ALL_PROVIDERS_FAILED"


@pytest.mark.asyncio
async def test_no_active_provider_raises():
    factory = _ScriptedFactory({"BOCHA": _ScriptedAdapter([_HIT_A])})
    orch = WebSearchOrchestrator([_cfg("BOCHA", 0, active=False)], factory)
    with pytest.raises(WebSearchError) as ei:
        await orch.search("q")
    assert ei.value.code == "NO_PROVIDER"
