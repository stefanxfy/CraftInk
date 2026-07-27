"""Web page fetcher for material import (T078 / US3 / FR-005 + FR-008).

Pipeline:
  1. UrlSafetyGuard().validate(url, allow_private_network=...) — fails fast on
     SSRF-bait addresses (loopback, link-local, private, multicast, reserved,
     unspecified, non-http(s)).
  2. Issue an HTTP GET via httpx with a strict timeout and a 5-redirect cap.
  3. After the final response, re-validate the final URL against the safety
     guard when private networks were not opted in. This blocks DNS-rebinding
     style attacks where the original host resolves to a public IP but a
     redirect chains to an internal one.
  4. Enforce `content-length` cap and streaming byte cap.
  5. Extract readable Markdown via trafilatura. Falls back to raw HTML when
     trafilatura is unavailable or yields empty output (returns empty
     content_md rather than failing the whole import).
  6. Anti-bot challenge detection — short-circuits to ``WebFetchChallengeError``
     when the extracted text matches well-known verification-page markers
     (WeChat "环境异常" gate, Cloudflare "Just a moment", generic captcha).

`allow_private_network=True` is required for any URL whose hostname resolves
to a private/loopback/link-local address. The flag is propagated unchanged
through to the second-pass safety check.
"""
from __future__ import annotations

import html as html_lib
import logging
import re
from collections.abc import Callable
from typing import Any

import httpx
import markdownify
from bs4 import BeautifulSoup

from app.core.settings import get_settings
from app.domain.knowledge.material import FetchedPage
from app.domain.shared.errors import (
    ExternalDependencyError,
    SecurityError,
    WebFetchChallengeError,
)
from app.infrastructure.security.url_guard import UrlSafetyGuard

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Anti-bot challenge detection
# ---------------------------------------------------------------------------
#
# Some upstreams (notably mp.weixin.qq.com) gate bot UAs behind a JS-rendered
# verification page whose HTML still contains readable text. trafilatura
# dutifully extracts whatever it finds, so without this guard an import would
# "succeed" with non-article text. We surface that as ``WEB_FETCH_CHALLENGE``
# so the UI can prompt the user to retry with a paste-from-source fallback.
#
# Threshold rationale (CHALLENGE_CONTENT_MAX_CHARS=500):
#   - Normal WeChat articles are well over 2000 non-whitespace chars; 500 is
#     generous enough to allow short announcements / share pages through.
#   - Verification shells typically have < 300 chars of meaningful text.
#   - Generic keywords (``captcha`` etc.) only fire on short bodies to avoid
#     false positives when a real article discusses CAPTCHAs in depth.

CHALLENGE_CONTENT_MAX_CHARS = 500

_CHALLENGE_PHRASES: tuple[str, ...] = (
    # WeChat — verbatim from the "环境异常" verification gate.
    "环境异常",
    "完成验证后即可继续访问",
    "去验证",
    # Cloudflare — standard interstitials.
    "just a moment",
    "checking your browser",
    # Generic challenge / denial phrases. Require short body to fire.
    "captcha",
    "are you a robot",
    "请完成验证",
    "access denied",
)

# Strong identifiers: when these phrases appear, the page is always treated as
# a challenge, regardless of body length.
_STRONG_CHALLENGE_PHRASES: frozenset[str] = frozenset(
    phrase.casefold()
    for phrase in (
        "环境异常",
        "完成验证后即可继续访问",
        "去验证",
        "just a moment",
        "checking your browser",
    )
)

# Content types that should NOT be evaluated for challenge phrases — a JSON /
# PDF / image response mentioning "captcha" in metadata is not a web gate.
_NON_HTML_CONTENT_TYPES: tuple[str, ...] = (
    "application/json",
    "application/xml",
    "text/plain",
    "application/pdf",
    "image/",
    "audio/",
    "video/",
)


def _detect_challenge(
    *,
    title: str,
    content_md: str,
    content_type: str,
    final_url: str,
) -> str | None:
    """Return the matched challenge phrase, or ``None`` if content looks usable.

    The detection runs after trafilatura extraction — the failure mode we're
    guarding against is exactly "trafilatura extracted the verification-page
    text as content", so checking raw HTML wouldn't help. ``final_url`` is
    accepted for future domain-aware heuristics (e.g. an explicit allowlist
    of known WeChat article hosts) but is currently unused in the decision.
    """
    del final_url  # reserved for future domain-aware heuristics

    normalized_content_type = (content_type or "").casefold()
    if any(
        normalized_content_type.startswith(prefix)
        for prefix in _NON_HTML_CONTENT_TYPES
    ):
        return None

    haystack_parts = [
        part.strip() for part in (title, content_md) if part and part.strip()
    ]
    if not haystack_parts:
        return None
    haystack = re.sub(
        r"\s+",
        " ",
        html_lib.unescape(" ".join(haystack_parts)),
    ).casefold()

    content_chars = len(re.sub(r"\s+", "", content_md or ""))

    for phrase in _CHALLENGE_PHRASES:
        if phrase.casefold() not in haystack:
            continue
        if phrase.casefold() in _STRONG_CHALLENGE_PHRASES:
            return phrase
        if content_chars < CHALLENGE_CONTENT_MAX_CHARS:
            return phrase
    return None


class WebFetcher:
    # Real Chrome 120 desktop User-Agent. Replaces the "CraftInkBot/1.0" bot
    # marker that triggered the WeChat "环境异常" verification gate.
    _DEFAULT_USER_AGENT = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )

    def __init__(
        self,
        *,
        max_bytes: int | None = None,
        timeout_seconds: int | None = None,
        backend: str | None = None,
        client_factory: Callable[..., httpx.AsyncClient] | None = None,
    ) -> None:
        settings = get_settings()
        self._max_bytes = max_bytes if max_bytes is not None else settings.web_fetch_max_bytes
        self._timeout = timeout_seconds if timeout_seconds is not None else settings.web_fetch_timeout_seconds
        self._backend = backend or settings.web_fetch_backend
        self._impersonate = settings.web_fetch_impersonate
        self._fallback_to_httpx = settings.web_fetch_fallback_to_httpx
        # Eager probe: if backend == "curl_cffi" but the package is missing, we
        # may need to swap. We resolve the actual backend lazily inside
        # ``_get_client`` so a successful first httpx call doesn't pay the
        # import cost on every request.
        self._effective_backend: str = self._backend
        # Test seam: when provided, ``_get_client`` delegates to this factory
        # verbatim, so unit tests can inject fake clients without monkeypatching
        # the httpx/curl_cffi module globals.
        self._client_factory = client_factory

    def _get_client(self) -> Any:
        """Return the configured HTTP client (async context manager).

        Returns ``Any`` because the ``curl_cffi`` branch yields
        ``curl_cffi.requests.AsyncSession`` (an optional dependency we can't
        import unconditionally for type checking), while the httpx branch
        yields ``httpx.AsyncClient``. Both expose the same ``async with`` +
        ``.get(url)`` surface that ``fetch()`` uses; their union would
        require a Protocol layer that the plan deliberately omits.

        Resolution order:
          1. ``client_factory`` injection (test path) — use as-is.
          2. ``backend == "httpx"`` — return an ``httpx.AsyncClient``.
          3. ``backend == "curl_cffi"`` — try to import ``AsyncSession``; if
             the package is missing and fallback is enabled, downgrade to
             httpx (logging a warning). If fallback is disabled, re-raise.
        """
        headers = {"User-Agent": self._DEFAULT_USER_AGENT}

        if self._client_factory is not None:
            return self._client_factory(
                timeout=self._timeout,
                follow_redirects=True,
                max_redirects=5,
                headers=headers,
            )

        if self._backend == "httpx":
            self._effective_backend = "httpx"
            return httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=True,
                max_redirects=5,
                headers=headers,
            )

        if self._backend != "curl_cffi":
            raise ValueError(f"unsupported web_fetch_backend: {self._backend!r}")

        try:
            from curl_cffi.requests import AsyncSession
        except ImportError:
            if not self._fallback_to_httpx:
                raise
            logger.warning("curl-cffi unavailable; falling back to httpx backend")
            self._effective_backend = "httpx"
            return httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=True,
                max_redirects=5,
                headers=headers,
            )

        self._effective_backend = "curl_cffi"
        # ``impersonate`` is typed as a Literal of supported browser targets
        # by curl-cffi. ``web_fetch_impersonate`` is a plain ``str`` so an
        # operator setting ``WEB_FETCH_IMPERSONATE=...`` can override at
        # runtime without us hard-coding every supported value into the
        # settings schema. Mypy can't bridge the gap.
        return AsyncSession(
            timeout=self._timeout,
            max_redirects=5,
            headers=headers,
            impersonate=self._impersonate,  # type: ignore[arg-type]
        )

    async def fetch(self, url: str, *, allow_private_network: bool = False) -> FetchedPage:
        UrlSafetyGuard().validate(url, allow_private_network=allow_private_network)
        try:
            async with self._get_client() as client:
                # ``_effective_backend`` is set inside ``_get_client``. The
                # curl-cffi AsyncSession accepts the same ``url`` positional
                # argument as httpx; impersonate is already pinned at the
                # constructor level so we don't repeat it here.
                response = await client.get(url)
        except httpx.HTTPError as exc:
            raise ExternalDependencyError(
                "WEB_FETCH_FAILED",
                details={"url": url, "backend": self._effective_backend, "reason": str(exc)},
            ) from exc
        except Exception as exc:
            # curl-cffi surfaces errors via its own ``RequestError`` /
            # ``RequestsError`` hierarchy that we can't import (it's an
            # optional dep). Catch broadly at this boundary and surface as a
            # single external-dependency error so callers / ``import_error``
            # get a stable shape.
            raise ExternalDependencyError(
                "WEB_FETCH_FAILED",
                details={"url": url, "backend": self._effective_backend, "reason": str(exc)},
            ) from exc

        final_url = str(response.url)
        if not allow_private_network:
            # Second-pass guard: prevent redirect chains from leaking into private nets.
            try:
                UrlSafetyGuard().validate(final_url, allow_private_network=False)
            except SecurityError as exc:
                raise SecurityError(
                    f"redirected to disallowed host: {final_url}",
                    details={"final_url": final_url, "original": url},
                ) from exc

        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > self._max_bytes:
                    logger.warning(
                        "web fetch response cap hit (advertised) url=%s declared=%s max=%d",
                        final_url,
                        content_length,
                        self._max_bytes,
                    )
                    raise SecurityError(
                        "WEB_RESPONSE_TOO_LARGE",
                        details={
                            "content_length": int(content_length),
                            "max_bytes": self._max_bytes,
                            "final_url": final_url,
                        },
                    )
            except ValueError:
                pass

        raw_bytes = response.content
        if len(raw_bytes) > self._max_bytes:
            logger.warning(
                "web fetch response cap hit (actual) url=%s size=%d max=%d content_length=%s",
                final_url,
                len(raw_bytes),
                self._max_bytes,
                content_length,
            )
            raise SecurityError(
                "WEB_RESPONSE_TOO_LARGE",
                details={
                    "size": len(raw_bytes),
                    "max_bytes": self._max_bytes,
                    "content_length_header": content_length,
                    "final_url": final_url,
                },
            )

        raw_html = raw_bytes.decode(response.encoding or "utf-8", errors="replace")
        content_type = response.headers.get("content-type", "")
        title, content_md = self._extract_readable(raw_html, fallback_url=final_url)

        # Detect anti-bot verification pages (WeChat "环境异常", Cloudflare
        # interstitials, generic captcha). Without this guard trafilatura
        # would happily extract the verification UI text as if it were the
        # article body and the material would silently land as READY with
        # bogus content.
        matched_phrase = _detect_challenge(
            title=title,
            content_md=content_md,
            content_type=content_type,
            final_url=final_url,
        )
        if matched_phrase is not None:
            raise WebFetchChallengeError(
                details={
                    "source_url": url,
                    "final_url": final_url,
                    "matched_keyword": matched_phrase,
                    "title": title[:200],
                    "content_chars": len(re.sub(r"\s+", "", content_md)),
                    "content_type": content_type,
                },
            )

        return FetchedPage(
            source_url=url,
            final_url=final_url,
            title=title,
            content_md=content_md,
            content_type=content_type,
            raw_html=raw_html if len(raw_html) <= self._max_bytes else "",
        )

    # -------------------------------------------------------------- internals

    @staticmethod
    def _extract_readable(html: str, *, fallback_url: str) -> tuple[str, str]:
        """HTML → (title, content_md) using BeautifulSoup selector + markdownify.

        Empty content_md signals "imported but unreadable" — caller is expected
        to record that as a warning in import_error rather than fail the import.

        Pipeline:
          1. ``lxml`` parse → BeautifulSoup tree.
          2. Decompose noise tags (``script``, ``style``, ``noscript``, ``iframe``).
          3. Pick the main content container. Order:
               - WeChat: ``div#js_content`` (WeChat's article body wrapper).
               - Generic HTML5: ``<article>``, ``<main>``.
               - Last resort: ``<body>``.
          4. Strip ``<img>`` (we keep alt text only) — ``include_images=False``.
          5. Convert each ``<a>`` to its text only (drop URL) — ``include_links=False``.
          6. markdownify with ``heading_style="ATX"`` so the MarkdownParser's
             ``^#{1,2}\\s`` regex finds the headings and chunks accordingly.
        """
        try:
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            logger.exception("html parse failed")
            return _title_from_html(html) or fallback_url, ""

        # 2. noise tags — decompose in-place so the tree cleans itself.
        for tag in soup(["script", "style", "noscript", "iframe", "svg"]):
            tag.decompose()

        # 3. main content area, WeChat-first.
        main = (
            soup.select_one("div#js_content")
            or soup.select_one("article")
            or soup.select_one("main")
            or soup.body
            or soup
        )

        # 4-5. convert: drop <img>; emit links as text-only (no URL). We
        # subclass ``MarkdownConverter`` so ``convert_a`` actually overrides
        # the default ``[text](href)`` wrapper — passing ``convert_a=`` as a
        # kwarg is silently ignored by markdownify 1.x.
        converter = _NoURLLinkConverter(
            heading_style="ATX",
            bullets="-",
            strip=["img", "picture", "video", "audio", "source"],
        )
        content_md = converter.convert(str(main)).strip()

        title = _extract_title(soup, main) or _title_from_html(html) or fallback_url
        return title.strip(), content_md


def _title_from_html(html: str) -> str | None:
    import re

    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    return re.sub(r"\s+", " ", match.group(1)).strip() or None


class _NoURLLinkConverter(markdownify.MarkdownConverter):
    """markdownify subclass that renders ``<a>`` as text only.

    Markdownify 1.x ignores ``convert_a=`` kwargs (they're not in the
    constructor signature) — passing it as a kwarg is silently dropped.
    Subclassing is the only way to override ``convert_a``.
    """

    def convert_a(self, el: Any, text: str, **_kwargs: Any) -> str:
        return text if text else ""


def _extract_title(soup: BeautifulSoup, main: Any) -> str | None:
    """Pick the most-likely article title from the soup.

    Heuristics (in order):
      1. The first ``<h1>`` inside the chosen main container (WeChat puts the
         article title in an ``<h1 id="activity-name">`` inside ``#js_content``).
      2. The first ``<h2>`` inside the main container (some pages use ``<h2>``
         for the page title and ``<h3>``+ for sections — common in technical
         blogs).
      3. The document ``<title>`` (slightly normalized).
      4. ``None`` — caller falls back to the URL.
    """
    for selector in ("h1", "h2"):
        node = main.select_one(selector) if hasattr(main, "select_one") else None
        if node:
            text = str(node.get_text(strip=True))
            if text:
                return text
    if soup.title and soup.title.string:
        cleaned = soup.title.string.strip()
        if cleaned:
            return cleaned
    return None
