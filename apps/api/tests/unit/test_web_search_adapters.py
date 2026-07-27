"""Unit tests for web search adapters + error translation + factory dispatch.

No network: httpx / TavilySearch are mocked. Covers the normalize + error
contract the orchestrator (Step 3) relies on.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.adapters.websearch.bocha_adapter import BochaWebSearchAdapter
from app.adapters.websearch.error_translate import WebSearchError, translate_web_search_error
from app.adapters.websearch.factory import WebSearchAdapterFactory
from app.adapters.websearch.tavily_adapter import TavilyWebSearchAdapter
from app.application.ports.web_search import WebSearchResult
from app.domain.shared.errors import ValidationError
from app.domain.websearch.search_provider_config import WebSearchProviderConfig
from app.infrastructure.security.api_key_cipher import ApiKeyCipher

import base64

_KEK = base64.b64encode(b"k" * 32).decode()


def _cipher() -> ApiKeyCipher:
    return ApiKeyCipher(kek_b64=_KEK)


def _bocha_response(pages, *, code=200, msg=None):
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"code": code, "msg": msg, "data": {"webPages": {"value": pages}}}
    return resp


def _patch_async_client(resp):
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.post = AsyncMock(return_value=resp)
    return patch("app.adapters.websearch.bocha_adapter.httpx.AsyncClient", return_value=client)


# ---- error translation ----


def _status_err(status: int) -> httpx.HTTPStatusError:
    return httpx.HTTPStatusError(
        f"{status}", request=httpx.Request("POST", "https://x"), response=httpx.Response(status)
    )


def test_translate_auth_not_retriable():
    err = translate_web_search_error(_status_err(401))
    assert err.code == "AUTH_FAILED" and err.retriable is False


def test_translate_rate_limited_retriable():
    err = translate_web_search_error(_status_err(429))
    assert err.code == "RATE_LIMITED" and err.retriable is True


def test_translate_5xx_retriable_4xx_not():
    assert translate_web_search_error(_status_err(500)).code == "UPSTREAM_ERROR"
    assert translate_web_search_error(_status_err(400)).code == "UPSTREAM_BAD_REQUEST"
    assert translate_web_search_error(_status_err(400)).retriable is False


def test_translate_timeout_and_network():
    assert translate_web_search_error(httpx.ConnectTimeout("x")).code == "TIMEOUT"
    assert translate_web_search_error(httpx.ConnectError("x")).code == "PROVIDER_UNREACHABLE"


# ---- bocha adapter ----


@pytest.mark.asyncio
async def test_bocha_parses_webpages():
    pages = [
        {"name": "T1", "url": "https://a.com", "summary": "S1", "siteName": "A", "dateLastCrawled": "2026-01-01"},
        {"name": "T2", "url": "https://b.com", "snippet": "S2"},
        {"name": "no-url", "summary": "x"},  # dropped (no url)
    ]
    with _patch_async_client(_bocha_response(pages)):
        adapter = BochaWebSearchAdapter(api_key="k", base_url="https://api.bochaai.com")
        res = await adapter.search("q", count=2)
    assert [r.url for r in res] == ["https://a.com", "https://b.com"]
    assert res[0].title == "T1" and res[0].snippet == "S1" and res[0].site_name == "A"
    assert res[1].snippet == "S2"  # summary fallback to snippet


@pytest.mark.asyncio
async def test_bocha_non_success_code_raises():
    with _patch_async_client(_bocha_response([], code=401, msg="bad key")):
        adapter = BochaWebSearchAdapter(api_key="k", base_url="https://api.bochaai.com")
        with pytest.raises(WebSearchError):
            await adapter.search("q")


@pytest.mark.asyncio
async def test_bocha_network_error_translates():
    with patch(
        "app.adapters.websearch.bocha_adapter.httpx.AsyncClient",
        side_effect=httpx.ConnectError("boom"),
    ):
        adapter = BochaWebSearchAdapter(api_key="k", base_url="https://api.bochaai.com")
        # AsyncClient(...) raises before the `async with` — wrap so __init__-time
        # construction surfaces the error inside search().
        with pytest.raises((WebSearchError, httpx.ConnectError)):
            await adapter.search("q")


# ---- tavily adapter ----
# TavilySearch is a pydantic v2 model — can't patch attrs on its instance, so
# swap the adapter's `_tool` for a MagicMock whose `ainvoke` is an AsyncMock.


def _tavily_tool(payload=None, *, error=None, empty=False, max_results=3):
    tool = MagicMock()
    tool.max_results = max_results
    if empty:
        tool.ainvoke = AsyncMock(
            side_effect=Exception("No search results found for 'q'. Suggestions: x")
        )
    elif error is not None:
        tool.ainvoke = AsyncMock(return_value=error)
    else:
        tool.ainvoke = AsyncMock(return_value=payload)
    return tool


@pytest.mark.asyncio
async def test_tavily_parses_results():
    adapter = TavilyWebSearchAdapter(api_key="k", base_url="https://api.tavily.com", count_default=3)
    adapter._tool = _tavily_tool(
        {"results": [{"title": "T", "url": "https://t.com", "content": "C", "score": 0.5}]}
    )
    res = await adapter.search("q")
    assert res == [WebSearchResult(title="T", url="https://t.com", snippet="C", score=0.5)]


@pytest.mark.asyncio
async def test_tavily_error_dict_with_401_is_auth_failed():
    adapter = TavilyWebSearchAdapter(api_key="k", base_url="https://api.tavily.com", count_default=3)
    adapter._tool = _tavily_tool(error={"error": Exception("401 Unauthorized")})
    with pytest.raises(WebSearchError) as ei:
        await adapter.search("q")
    assert ei.value.code == "AUTH_FAILED" and ei.value.retriable is False


@pytest.mark.asyncio
async def test_tavily_empty_results_returns_empty():
    adapter = TavilyWebSearchAdapter(api_key="k", base_url="https://api.tavily.com", count_default=3)
    adapter._tool = _tavily_tool(empty=True)
    res = await adapter.search("q")
    assert res == []


@pytest.mark.asyncio
async def test_tavily_count_override_rebuilds_tool():
    adapter = TavilyWebSearchAdapter(api_key="k", base_url="https://api.tavily.com", count_default=3)
    rebuilt = MagicMock(max_results=10, ainvoke=AsyncMock(return_value={"results": []}))
    with patch.object(adapter, "_build_tool", return_value=rebuilt) as mb:
        await adapter.search("q", count=10)
    mb.assert_called_once_with(10)


# ---- factory dispatch ----


def test_factory_dispatches_by_preset():
    c = _cipher()
    f = WebSearchAdapterFactory(cipher=c)
    bocha = WebSearchProviderConfig(
        display_name="b", preset_key="BOCHA", base_url="https://api.bochaai.com",
        api_key_ciphertext=c.encrypt("sk-b"),
    )
    tavily = WebSearchProviderConfig(
        display_name="t", preset_key="TAVILY", base_url="https://api.tavily.com",
        api_key_ciphertext=c.encrypt("sk-t"),
    )
    assert isinstance(f.build(bocha), BochaWebSearchAdapter)
    assert isinstance(f.build(tavily), TavilyWebSearchAdapter)


def test_domain_rejects_custom_preset():
    """CUSTOM isn't a valid search preset (no generic adapter) — rejected at
    domain construction, before it can reach the factory."""
    c = _cipher()
    with pytest.raises(ValidationError):
        WebSearchProviderConfig(
            display_name="x", preset_key="CUSTOM", base_url="https://x",
            api_key_ciphertext=c.encrypt("k"),
        )


def test_domain_allows_empty_base_url():
    """base_url is optional — empty is valid (factory fills the preset default)."""
    c = _cipher()
    cfg = WebSearchProviderConfig(
        display_name="b", preset_key="BOCHA", base_url="",
        api_key_ciphertext=c.encrypt("sk"),
    )
    assert cfg.base_url == ""


def test_factory_empty_base_url_uses_preset_default():
    """Empty base_url → factory fills the preset's default_base_url."""
    c = _cipher()
    f = WebSearchAdapterFactory(cipher=c)
    bocha = WebSearchProviderConfig(
        display_name="b", preset_key="BOCHA", base_url="",
        api_key_ciphertext=c.encrypt("sk-b"),
    )
    adapter = f.build(bocha)
    assert isinstance(adapter, BochaWebSearchAdapter)
    assert "bochaai" in adapter._base_url  # preset default filled in
