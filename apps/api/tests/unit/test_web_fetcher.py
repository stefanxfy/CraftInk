# ruff: noqa: RUF001 - intentional Chinese punctuation in fixture strings
"""Unit tests for ``WebFetcher`` (challenge detection + backend routing).

Phase B coverage: ``_detect_challenge`` keyword/short-body logic and the
``WebFetchChallengeError`` wiring in ``fetch``.

Phase A coverage: ``backend`` selection (``curl_cffi`` vs ``httpx``),
``client_factory`` test seam, ``impersonate`` argument propagation, and the
ImportError → ``httpx`` fallback when ``curl_cffi`` is not installed.

All HTTP traffic is stubbed via the ``client_factory`` injection point on
``WebFetcher`` so tests never hit the network and are deterministic.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from app.adapters.knowledge.web_fetcher import (
    CHALLENGE_CONTENT_MAX_CHARS,
    WebFetcher,
    _detect_challenge,
)
from app.domain.shared.errors import (
    ExternalDependencyError,
    SecurityError,
    WebFetchChallengeError,
)

# =====================================================================
# Fixtures
# =====================================================================


WECHAT_CHALLENGE_HTML = """\
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>环境异常</title>
</head>
<body>
  <div id="js_content">
    当前环境异常，请完成验证后即可继续访问。
    <a href="javascript:;" id="verify">去验证</a>
  </div>
</body>
</html>
"""

LONG_ARTICLE_HTML = """\
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>CraftInk 使用指南</title>
</head>
<body>
  <article id="js_content">
    <h1>CraftInk 使用指南</h1>
    <p>这是一个正常的微信公众号长文示例。</p>
  </article>
</body>
</html>
"""


class _FakeResponse:
    """Mimics enough of ``httpx.Response`` for ``WebFetcher.fetch``."""

    def __init__(
        self,
        *,
        url: str,
        headers: dict[str, str] | None = None,
        content: bytes = b"",
        encoding: str = "utf-8",
        status_code: int = 200,
    ) -> None:
        self.url = url
        self.headers = headers or {"content-type": "text/html; charset=utf-8"}
        self.content = content
        self.encoding = encoding
        self.status_code = status_code


class _FakeAsyncClient:
    """Async context manager + .get() that returns a single canned response.

    Captures the kwargs passed to ``__init__`` and ``get`` so individual tests
    can assert against impersonate / timeout / etc.
    """

    def __init__(self, *args: object, response: _FakeResponse, **kwargs: object) -> None:
        self.init_args = args
        self.init_kwargs = kwargs
        self._response = response

    async def __aenter__(self) -> _FakeAsyncClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def get(self, url: str, **kwargs: object) -> _FakeResponse:
        self.get_url = url
        self.get_kwargs = kwargs
        return self._response


def _patch_extractor(
    monkeypatch: pytest.MonkeyPatch,
    *,
    title: str,
    content_md: str,
) -> None:
    """Stub ``WebFetcher._extract_readable`` so tests can drive the detection
    logic without round-tripping through BeautifulSoup + markdownify.

    Real-HTML coverage lives in ``test_extract_readable_real_html_*``; the
    rest of the suite stays fast and deterministic by feeding canned
    (title, content_md) tuples directly into the rest of the fetch pipeline.
    """

    def _fake(html: str, *, fallback_url: str) -> tuple[str, str]:
        return title, content_md

    monkeypatch.setattr(WebFetcher, "_extract_readable", staticmethod(_fake))


def _make_fetcher(
    response: _FakeResponse,
    *,
    raise_on_get: Exception | None = None,
    backend: str = "httpx",
    max_bytes: int | None = None,
    timeout_seconds: int | None = None,
) -> tuple[WebFetcher, list[_FakeAsyncClient]]:
    """Build a ``WebFetcher`` whose client comes from a fake factory.

    The returned list collects the fake client instances so callers can
    inspect ``init_kwargs`` / ``get_kwargs`` (e.g. for ``impersonate``,
    ``User-Agent``, ``timeout``).

    ``backend`` defaults to ``"httpx"`` so tests are deterministic — they
    never make real network calls even when the production default is
    ``curl_cffi``. ``max_bytes`` and ``timeout_seconds`` are forwarded to
    the constructor so tests that probe the size cap (bumped to 10 MB on
    2026-07-23) can pin a deterministic threshold without touching
    settings.
    """
    clients: list[_FakeAsyncClient] = []

    if raise_on_get is not None:

        class _RaisingClient(_FakeAsyncClient):
            def __init__(self, *args: object, response: _FakeResponse, **kwargs: object) -> None:
                super().__init__(*args, response=response, **kwargs)
                self._raise = raise_on_get

            async def get(self, url: str, **kwargs: object) -> _FakeResponse:
                raise self._raise  # type: ignore[misc]

        def _factory(**kwargs: object) -> _FakeAsyncClient:
            client = _RaisingClient(response=response, **kwargs)
            clients.append(client)
            return client
    else:

        def _factory(**kwargs: object) -> _FakeAsyncClient:
            client = _FakeAsyncClient(response=response, **kwargs)
            clients.append(client)
            return client

    fetcher = WebFetcher(
        backend=backend,
        client_factory=_factory,
        max_bytes=max_bytes,
        timeout_seconds=timeout_seconds,
    )
    return fetcher, clients


# =====================================================================
# Detection unit tests (_detect_challenge)
# =====================================================================


def test_detect_challenge_wechat_environment_exception() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="当前环境异常，请完成验证后即可继续访问",
            content_type="text/html; charset=utf-8",
            final_url="https://mp.weixin.qq.com/s/x",
        )
        == "环境异常"
    )


def test_detect_challenge_wechat_verify_instruction() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="请完成验证后即可继续访问",
            content_type="text/html; charset=utf-8",
            final_url="https://example.com",
        )
        == "完成验证后即可继续访问"
    )


def test_detect_challenge_wechat_go_verify_link() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="请点击下方按钮去验证后继续",
            content_type="text/html; charset=utf-8",
            final_url="https://example.com",
        )
        == "去验证"
    )


def test_detect_challenge_cloudflare_just_a_moment() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="Just a moment...",
            content_type="text/html",
            final_url="https://example.com",
        )
        == "just a moment"
    )


def test_detect_challenge_cloudflare_checking_browser() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="Checking your browser before accessing example.com.",
            content_type="text/html",
            final_url="https://example.com",
        )
        == "checking your browser"
    )


def test_detect_challenge_generic_captcha_on_short_body() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="Please solve this captcha to continue.",
            content_type="text/html",
            final_url="https://example.com",
        )
        == "captcha"
    )


def test_detect_challenge_generic_robot_phrase_on_short_body() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="Are you a robot? Verify below.",
            content_type="text/html",
            final_url="https://example.com",
        )
        == "are you a robot"
    )


def test_detect_challenge_chinese_verify_phrase_on_short_body() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="请完成验证后继续操作",
            content_type="text/html",
            final_url="https://example.com",
        )
        == "请完成验证"
    )


def test_detect_challenge_access_denied_on_short_body() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="Access Denied - You don't have permission.",
            content_type="text/html",
            final_url="https://example.com",
        )
        == "access denied"
    )


def test_no_challenge_generic_word_in_long_article() -> None:
    """A real article discussing CAPTCHAs at length must not be flagged."""
    long_body = (
        "Captcha systems have a long history. "
        "This article explores the design tradeoffs of captcha challenges, "
        "discusses accessibility concerns, and surveys modern replacements. "
    ) * 10  # ~1000 non-whitespace chars
    assert (
        _detect_challenge(
            title="A history of captchas",
            content_md=long_body,
            content_type="text/html",
            final_url="https://example.com",
        )
        is None
    )


def test_no_challenge_for_non_html_response() -> None:
    """JSON / PDF / image responses mentioning 'captcha' are not web gates."""
    assert (
        _detect_challenge(
            title="captcha",
            content_md='{"error": "captcha required"}',
            content_type="application/json",
            final_url="https://example.com/api",
        )
        is None
    )


def test_no_challenge_for_empty_content() -> None:
    assert (
        _detect_challenge(
            title="",
            content_md="",
            content_type="text/html",
            final_url="https://example.com",
        )
        is None
    )


def test_threshold_constant_is_500() -> None:
    """Guard against silent threshold drift."""
    assert CHALLENGE_CONTENT_MAX_CHARS == 500


# =====================================================================
# fetch() behavior tests — backend-agnostic via client_factory seam
# =====================================================================


async def test_fetch_raises_challenge_for_wechat_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_extractor(
        monkeypatch,
        title="环境异常",
        content_md="当前环境异常，请完成验证后即可继续访问。去验证",
    )
    response = _FakeResponse(
        url="https://mp.weixin.qq.com/s/example",
        content=WECHAT_CHALLENGE_HTML.encode(),
    )
    fetcher, _ = _make_fetcher(response)

    with pytest.raises(WebFetchChallengeError) as exc_info:
        await fetcher.fetch(
            "https://mp.weixin.qq.com/s/example",
            allow_private_network=False,
        )

    assert exc_info.value.code == "WEB_FETCH_CHALLENGE"
    assert "反爬" in str(exc_info.value)  # human-readable hint
    assert exc_info.value.details is not None
    assert exc_info.value.details["matched_keyword"] in {
        "环境异常",
        "完成验证后即可继续访问",
        "去验证",
    }
    assert exc_info.value.details["source_url"] == "https://mp.weixin.qq.com/s/example"
    assert exc_info.value.details["final_url"] == "https://mp.weixin.qq.com/s/example"


async def test_fetch_returns_long_article(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    long_body = (
        "CraftInk 使用指南。"
        "本文介绍项目初始化、素材导入、Markdown 处理、任务执行和结果查看。"
    ) * 20  # ~1200 non-whitespace chars, well above 500
    _patch_extractor(
        monkeypatch,
        title="CraftInk 使用指南",
        content_md=long_body,
    )
    response = _FakeResponse(
        url="https://mp.weixin.qq.com/s/normal",
        content=LONG_ARTICLE_HTML.encode(),
    )
    fetcher, _ = _make_fetcher(response)

    page = await fetcher.fetch(
        "https://mp.weixin.qq.com/s/normal",
        allow_private_network=False,
    )

    assert page.title == "CraftInk 使用指南"
    assert page.content_md == long_body.strip()
    assert page.source_url == "https://mp.weixin.qq.com/s/normal"
    assert page.final_url == "https://mp.weixin.qq.com/s/normal"


async def test_fetch_preserves_source_and_final_url_on_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_extractor(
        monkeypatch,
        title="Real Article",
        content_md="Real article content " * 100,  # >500 chars
    )
    response = _FakeResponse(
        url="https://www.example.com/canonical",
        content=LONG_ARTICLE_HTML.encode(),
    )
    fetcher, _ = _make_fetcher(response)

    page = await fetcher.fetch(
        "https://example.com/redirect-source",
        allow_private_network=False,
    )

    assert page.source_url == "https://example.com/redirect-source"
    assert page.final_url == "https://www.example.com/canonical"


async def test_fetch_rejects_oversized_content_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pin a small cap; the body's declared ``content-length`` exceeds it."""
    _patch_extractor(monkeypatch, title="x", content_md="x " * 1000)
    response = _FakeResponse(
        url="https://example.com",
        headers={"content-type": "text/html", "content-length": str(2 * 1024 * 1024)},
        content=b"<html></html>",
    )
    fetcher, _ = _make_fetcher(response, max_bytes=1024)

    with pytest.raises(SecurityError) as exc_info:
        await fetcher.fetch("https://example.com", allow_private_network=False)
    assert "WEB_RESPONSE_TOO_LARGE" in str(exc_info.value)
    assert exc_info.value.details["content_length"] == 2 * 1024 * 1024
    assert exc_info.value.details["max_bytes"] == 1024
    assert exc_info.value.details["final_url"] == "https://example.com"


async def test_fetch_rejects_oversized_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``content-length`` header may lie or be missing — guard by actual bytes.

    Pin a small cap (1 KB); ship 2 KB of content with no content-length
    header and expect the byte cap to fire on the post-read check.
    """
    _patch_extractor(monkeypatch, title="x", content_md="x " * 1000)
    response = _FakeResponse(
        url="https://example.com",
        headers={"content-type": "text/html"},  # no content-length
        content=b"x" * (2 * 1024),
    )
    fetcher, _ = _make_fetcher(response, backend="httpx", max_bytes=1024)

    with pytest.raises(SecurityError) as exc_info:
        await fetcher.fetch("https://example.com", allow_private_network=False)
    assert exc_info.value.details["size"] == 2 * 1024
    assert exc_info.value.details["max_bytes"] == 1024


def test_default_max_bytes_pin() -> None:
    """The production default cap must stay compatible with real WeChat
    long-form articles (3-6 MB). A silent drift here would re-bite us at
    runtime; pin it so this test fails loudly if anyone bumps or shrinks
    it without thinking through the trade-off.
    """
    from app.core.settings import get_settings

    get_settings.cache_clear()  # type: ignore[attr-defined]
    settings = get_settings()
    assert settings.web_fetch_max_bytes == 10 * 1024 * 1024


async def test_fetch_revalidates_redirect_to_private_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A public→private redirect must be blocked (DNS-rebinding style)."""
    response = _FakeResponse(
        url="http://127.0.0.1/admin",
        content=b"<html>private</html>",
    )
    fetcher, _ = _make_fetcher(response)

    with pytest.raises(SecurityError):
        await fetcher.fetch(
            "https://example.com/public-source",
            allow_private_network=False,
        )


async def test_fetch_wraps_httpx_error_as_external_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    _patch_extractor(monkeypatch, title="x", content_md="x " * 1000)
    fetcher, _ = _make_fetcher(
        _FakeResponse(url="https://example.com"),
        raise_on_get=httpx.ConnectError("boom"),
    )

    with pytest.raises(ExternalDependencyError) as exc_info:
        await fetcher.fetch("https://example.com", allow_private_network=False)
    assert exc_info.value.code == "EXTERNAL_DEPENDENCY_ERROR"
    assert "boom" in str(exc_info.value.details.get("reason", ""))


async def test_fetch_challenge_error_message_is_human_readable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Front-end renders str(exc); ensure the string is actionable, not raw."""
    _patch_extractor(
        monkeypatch,
        title="环境异常",
        content_md="当前环境异常，请完成验证后即可继续访问",
    )
    response = _FakeResponse(
        url="https://mp.weixin.qq.com/s/x",
        content=WECHAT_CHALLENGE_HTML.encode(),
    )
    fetcher, _ = _make_fetcher(response)

    with pytest.raises(WebFetchChallengeError) as exc_info:
        await fetcher.fetch("https://mp.weixin.qq.com/s/x")

    # Human-readable, Chinese, suggests a recovery path.
    assert "反爬" in str(exc_info.value)
    assert "Markdown" in str(exc_info.value)
    # And the English keyword is NOT in the message — it's only in details.
    assert "环境异常" not in str(exc_info.value)
    assert exc_info.value.details["matched_keyword"] == "环境异常"


async def test_fetch_blocks_challenge_even_with_long_body_when_strong_phrase_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Strong phrases (WeChat/Cloudflare) override the 500-char body threshold.

    A misconfigured upstream might inject "环境异常" into a long page; we still
    flag it rather than risk silently storing verification UI text as content.
    """
    body_with_phrase = (
        "正常段落 " * 200 + " 当前环境异常，请完成验证后即可继续访问"
    )
    _patch_extractor(monkeypatch, title="环境异常", content_md=body_with_phrase)
    response = _FakeResponse(
        url="https://mp.weixin.qq.com/s/long",
        content=WECHAT_CHALLENGE_HTML.encode(),
    )
    fetcher, _ = _make_fetcher(response)

    with pytest.raises(WebFetchChallengeError):
        await fetcher.fetch("https://mp.weixin.qq.com/s/long")


# =====================================================================
# fetch() User-Agent — must look like a real browser, not a bot marker
# =====================================================================


async def test_fetch_sends_chrome_user_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The WeChat gate keys off UA. We must impersonate a real browser."""
    _patch_extractor(monkeypatch, title="ok", content_md="ok body " * 100)
    response = _FakeResponse(
        url="https://example.com",
        content=LONG_ARTICLE_HTML.encode(),
    )
    fetcher, clients = _make_fetcher(response)

    await fetcher.fetch("https://example.com")

    assert clients, "client_factory must have been called"
    ua = clients[0].init_kwargs["headers"]["User-Agent"]
    assert "Chrome" in ua
    assert "Mozilla" in ua
    # Old bot marker must be gone.
    assert "CraftInkBot" not in ua


# =====================================================================
# Phase A — backend selection, impersonate, fallback
# =====================================================================


async def test_backend_httpx_uses_client_factory_independent_of_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``backend='httpx'`` + ``client_factory`` should bypass curl_cffi entirely.

    Even with the production default ``web_fetch_backend == "curl_cffi"``,
    passing an explicit backend + client_factory is the canonical test
    path: the factory is invoked, the fake response is returned, no real
    network call is made.
    """
    _patch_extractor(monkeypatch, title="ok", content_md="ok body " * 100)
    response = _FakeResponse(url="https://example.com", content=LONG_ARTICLE_HTML.encode())
    fetcher, clients = _make_fetcher(response, backend="httpx")

    page = await fetcher.fetch("https://example.com")

    assert page.title == "ok"
    assert clients, "client_factory must have been called"
    # Default test backend is httpx; effective_backend reflects that.
    assert fetcher._effective_backend == "httpx"


async def test_backend_curl_cffi_constructs_async_session_with_impersonate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default backend is ``curl_cffi``; ``client_factory`` is skipped, but
    we still want to assert the construction path didn't fall back. We
    monkeypatch ``curl_cffi.requests.AsyncSession`` to capture the kwargs.
    """
    import sys
    import types

    captured: dict[str, Any] = {}

    class _FakeAsyncCurlSession:
        def __init__(self, *args: object, **kwargs: object) -> None:
            captured["init_args"] = args
            captured["init_kwargs"] = kwargs

        async def __aenter__(self) -> _FakeAsyncCurlSession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def get(self, url: str, **kwargs: object) -> _FakeResponse:
            captured["get_url"] = url
            captured["get_kwargs"] = kwargs
            return _FakeResponse(
                url=url,
                content=LONG_ARTICLE_HTML.encode(),
            )

    fake_requests = types.ModuleType("curl_cffi.requests")
    fake_requests.AsyncSession = _FakeAsyncCurlSession  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "curl_cffi.requests", fake_requests)
    monkeypatch.setitem(sys.modules, "curl_cffi", types.ModuleType("curl_cffi"))

    _patch_extractor(monkeypatch, title="ok", content_md="ok body " * 100)

    fetcher = WebFetcher(backend="curl_cffi")
    page = await fetcher.fetch("https://example.com/article")

    assert page.title == "ok"
    # impersonate must be forwarded to the AsyncSession constructor.
    assert captured["init_kwargs"]["impersonate"] == "chrome120"
    assert captured["init_kwargs"]["max_redirects"] == 5
    assert "User-Agent" in captured["init_kwargs"]["headers"]
    # The client used the impersonate path; effective_backend reflects it.
    assert fetcher._effective_backend == "curl_cffi"


async def test_backend_curl_cffi_missing_falls_back_to_httpx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ``curl_cffi`` import fails and fallback is enabled, we degrade
    gracefully to the httpx backend rather than crashing the worker.

    We do NOT pass ``client_factory`` — we want the curl_cffi → httpx
    branch inside ``_get_client`` to be exercised. The fallback
    ``httpx.AsyncClient`` is intercepted via module-level monkeypatch so
    no real network call is made.
    """
    import builtins
    import sys

    import app.adapters.knowledge.web_fetcher as wf_module

    real_import = builtins.__import__

    def _fake_import(name: str, *args: object, **kwargs: object) -> Any:
        if name == "curl_cffi.requests" or name == "curl_cffi":
            raise ImportError("simulated missing curl-cffi")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake_import)
    # Ensure no cached module of curl_cffi is around.
    monkeypatch.delitem(sys.modules, "curl_cffi", raising=False)
    monkeypatch.delitem(sys.modules, "curl_cffi.requests", raising=False)

    _patch_extractor(monkeypatch, title="ok", content_md="ok body " * 100)
    response = _FakeResponse(url="https://example.com", content=LONG_ARTICLE_HTML.encode())

    def _fake_httpx_client(**_kwargs: object) -> _FakeAsyncClient:
        return _FakeAsyncClient(response=response)

    # Patch where the import lands (web_fetcher.py does ``from
    # curl_cffi.requests import AsyncSession``, then ``httpx.AsyncClient``,
    # so the httpx reference is the module-level name in web_fetcher).
    monkeypatch.setattr(wf_module.httpx, "AsyncClient", _fake_httpx_client)

    fetcher = WebFetcher(backend="curl_cffi")
    page = await fetcher.fetch("https://example.com")

    assert page.title == "ok"
    # After the curl-cffi ImportError, the fallback constructed an httpx
    # client; _effective_backend should reflect that.
    assert fetcher._effective_backend == "httpx"


async def test_backend_curl_cffi_missing_raises_when_fallback_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With ``web_fetch_fallback_to_httpx=False`` and no curl_cffi, we let
    the ImportError propagate so operators get a loud failure instead of
    silently downgrading."""
    import builtins
    import sys

    real_import = builtins.__import__

    def _fake_import(name: str, *args: object, **kwargs: object) -> Any:
        if name == "curl_cffi.requests" or name == "curl_cffi":
            raise ImportError("simulated missing curl-cffi")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fake_import)
    monkeypatch.delitem(sys.modules, "curl_cffi", raising=False)
    monkeypatch.delitem(sys.modules, "curl_cffi.requests", raising=False)

    # Build a Settings instance via the real ``get_settings`` but override
    # the fallback flag for this test.
    from app.core.settings import get_settings

    get_settings.cache_clear()  # type: ignore[attr-defined]
    monkeypatch.setenv("WEB_FETCH_FALLBACK_TO_HTTPX", "false")

    # No client_factory so the curl_cffi path is exercised.
    with pytest.raises(ImportError, match="curl-cffi"):
        WebFetcher(backend="curl_cffi")._get_client()


async def test_invalid_backend_raises_value_error() -> None:
    """An unrecognised ``web_fetch_backend`` must fail loudly at construction
    time, not on the first request."""
    with pytest.raises(ValueError, match="unsupported web_fetch_backend"):
        WebFetcher(backend="bogus")._get_client()


async def test_client_factory_takes_precedence_over_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-None ``client_factory`` is the canonical test seam and must
    short-circuit any backend branching — regardless of which backend was
    requested."""
    _patch_extractor(monkeypatch, title="ok", content_md="ok body " * 100)
    response = _FakeResponse(url="https://example.com", content=LONG_ARTICLE_HTML.encode())
    fetcher, clients = _make_fetcher(response, backend="curl_cffi")

    page = await fetcher.fetch("https://example.com")

    assert page.title == "ok"
    assert clients, "client_factory must have been called"


# =====================================================================
# Real-HTML extraction — exercises BeautifulSoup + markdownify directly
# (no stub). These tests guard against regressions in the actual
# HTML → Markdown formatting path that the stub-based fetch() tests
# above deliberately bypass.
# =====================================================================


WECHAT_REAL_HTML = (
    "<html>"
    "<head><title>浏览器标题冗余</title></head>"
    "<body>"
    "<script>alert('noise')</script>"
    "<style>p { color: red; }</style>"
    "<div id=\"js_content\">"
    "<h1>ThreadPoolExecutor 解析</h1>"
    "<h2>一、前言</h2>"
    "<p>Java线程池是<strong>高频使用</strong>场景。</p>"
    "<pre><code>ExecutorService pool = Executors.newFixedThreadPool(8);</code></pre>"
    "<h2>二、execute提交任务</h2>"
    "<p>execute方法接受一个<code>Runnable</code>任务。</p>"
    "<h2>三、addWorker创建并启动工作线程</h2>"
    "<p>addWorker负责线程创建。</p>"
    "</div>"
    "</body></html>"
)


def test_extract_readable_targets_js_content() -> None:
    """WeChat wraps its article body in ``div#js_content`` — that's the
    selector we must hit, not ``body`` (which contains nav, sidebar,
    sharebar, and script tags)."""
    title, md = WebFetcher._extract_readable(WECHAT_REAL_HTML, fallback_url="https://x/x")
    # H1 from the chosen area is preferred over the document <title>.
    assert title == "ThreadPoolExecutor 解析"
    # The page-level noise must be stripped.
    assert "alert" not in md
    assert "color: red" not in md
    # 3 H2 sections survive the conversion.
    assert "## 一、前言" in md
    assert "## 二、execute提交任务" in md
    assert "## 三、addWorker创建并启动工作线程" in md
    # Bold + inline code + fenced code block all preserved.
    assert "**高频使用**" in md
    assert "`Runnable`" in md
    assert "```" in md  # <pre><code> → fenced block
    assert "Executors.newFixedThreadPool(8);" in md


def test_extract_readable_falls_back_to_article_main_body() -> None:
    """Non-WeChat pages without ``#js_content`` should fall back to
    ``<article>`` → ``<main>`` → ``<body>``."""
    html = (
        "<html><body>"
        "<h2 id=\"a\">Section A</h2><p>alpha body</p>"
        "<h2 id=\"b\">Section B</h2><p>beta body</p>"
        "</body></html>"
    )
    title, md = WebFetcher._extract_readable(html, fallback_url="https://x/x")
    assert title == "Section A"
    assert "## Section A" in md
    assert "## Section B" in md
    assert "alpha body" in md
    assert "beta body" in md


def test_extract_readable_strips_image_tags_keeps_link_text() -> None:
    """``include_images=False`` drops ``<img>``; ``include_links=False``
    keeps link text but drops the URL (``[text](url)`` → ``text``)."""
    html = (
        "<html><body><article>"
        "<h1>Page</h1>"
        "<p>Read the <a href=\"https://docs.example.com/spec\">official spec</a>"
        " and see <img src=\"diagram.png\" alt=\"diagram\">.</p>"
        "</article></body></html>"
    )
    _title, md = WebFetcher._extract_readable(html, fallback_url="https://x/x")
    assert "official spec" in md
    assert "docs.example.com" not in md  # URL stripped from <a>
    assert "diagram.png" not in md  # <img> dropped
    assert "<img" not in md


def test_extract_readable_handles_malformed_html() -> None:
    """Garbage HTML must not crash extraction — return empty markdown
    rather than blowing up the import job."""
    # missing closing tags, stray <>&
    html = "<html><body><h1>broken<h2>oops"
    _title, md = WebFetcher._extract_readable(html, fallback_url="https://x/x")
    # lxml recovers enough text; we don't assert on shape, only on no-raise
    # and that something readable came out.
    assert isinstance(md, str)
    assert "broken" in md or "oops" in md


def test_extract_readable_returns_fallback_url_when_nothing_usable() -> None:
    """A page with no <title> / no <h1> falls back to the URL."""
    html = "<html><body><p>nothing</p></body></html>"
    title, _md = WebFetcher._extract_readable(html, fallback_url="https://x/fallback")
    assert title == "https://x/fallback"


def test_fetch_real_wechat_html_yields_multiple_chunks_via_parser() -> None:
    """End-to-end regression: WeChat HTML through WebFetcher → MarkdownParser
    must yield >= 3 chunks (one per ## section). This is the original
    user complaint ("only 1 chunk for a 5000-char WeChat article")."""
    from app.adapters.knowledge.markdown_parser import MarkdownParser

    _title, md = WebFetcher._extract_readable(WECHAT_REAL_HTML, fallback_url="https://x/x")
    parser = MarkdownParser()
    chunks = parser.parse(md, material_id=None)
    assert len(chunks) >= 3, f"expected ≥3 chunks (one per ## section), got {len(chunks)}"
    # Each section heading must be present in at least one chunk.
    joined = "\n".join(c.content_md for c in chunks)
    for heading in ("一、前言", "execute提交任务", "addWorker"):
        assert heading in joined, f"chunked output lost heading: {heading}"


def test_fetch_real_wechat_challenge_html_still_detected() -> None:
    """End-to-end regression: even with markdownify formatting noise
    (extra whitespace, ``` fences), the challenge detector must still
    catch the WeChat verification shell."""
    challenge_html = (
        "<html><body><div id=\"js_content\">"
        "<h1>环境异常</h1>"
        "<p>当前环境异常,请完成验证后即可继续访问。</p>"
        "<a href=\"javascript:;\">去验证</a>"
        "</div></body></html>"
    )
    _title, md = WebFetcher._extract_readable(challenge_html, fallback_url="https://x/x")
    assert "环境异常" in md
    assert "去验证" in md
    # Note: this only verifies the extractor preserves the markers — the
    # full fetch() → WebFetchChallengeError path is covered separately.


# Silence unused-import warning on Callable when the test module is imported
# but no tests from this section are collected (e.g. when running a subset).
_ = Callable
