"""Tavily web search adapter — wraps the official langchain-tavily package.

Uses ``langchain_tavily.TavilySearch`` (LangChain + Tavily co-maintained) so we
inherit the Tavily API plumbing instead of re-implementing HTTP. The adapter:

  * decrypts the api key from config and passes it as ``tavily_api_key``;
  * calls ``TavilySearch.ainvoke`` and normalizes the dict response to
    ``list[WebSearchResult]``;
  * re-surfaces failures as ``WebSearchError`` so the orchestrator can fail over.

Two TavilySearch quirks handled here:
  1. ``max_results`` / ``include_*`` are construction-time params (forbidden
     per-invoke) — so ``count_default`` is baked in at build time; a differing
     per-call ``count`` rebuilds the tool.
  2. TavilySearch swallows non-empty-result exceptions into ``{"error": e}``
     and raises ``ToolException`` ONLY on empty results — we map both.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from langchain_tavily import TavilySearch

from app.adapters.websearch.error_translate import WebSearchError
from app.application.ports.web_search import WebSearchPort, WebSearchResult

logger = logging.getLogger(__name__)


def _translate_tavily_error(exc: BaseException) -> WebSearchError:
    """Classify a TavilySDK exception by message substring.

    TavilySearch wraps failures in ``{"error": e}`` and the underlying SDK's
    exception types aren't httpx, so we match on the message rather than
    ``isinstance``. Defaults to retriable UPSTREAM_ERROR so the orchestrator
    can fail over on anything unmatched.
    """
    msg = f"{exc.__class__.__name__}: {str(exc)[:200]}"
    low = msg.lower()
    if any(k in low for k in ("401", "403", "unauthor", "api key", "invalid api")):
        return WebSearchError(f"AUTH_FAILED {msg}", code="AUTH_FAILED", retriable=False)
    if any(k in low for k in ("429", "rate limit", "rate_limit")):
        return WebSearchError(f"RATE_LIMITED {msg}", code="RATE_LIMITED", retriable=True)
    if any(k in low for k in ("timeout", "timed out")):
        return WebSearchError(f"TIMEOUT {msg}", code="TIMEOUT", retriable=True)
    if any(k in low for k in ("connect", "unreachable", "connection", "network")):
        return WebSearchError(
            f"PROVIDER_UNREACHABLE {msg}", code="PROVIDER_UNREACHABLE", retriable=True
        )
    return WebSearchError(f"UPSTREAM_ERROR {msg}", code="UPSTREAM_ERROR", retriable=True)


class TavilyWebSearchAdapter(WebSearchPort):
    """Tavily search via the official langchain-tavily package."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.tavily.com",
        count_default: int = 5,
        timeout_seconds: int = 30,  # noqa: ARG002 — TavilySearch doesn't expose timeout; kept for symmetry
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._count_default = count_default
        self._tool = self._build_tool(count_default)

    def _build_tool(self, count: int) -> TavilySearch:
        return TavilySearch(
            tavily_api_key=self._api_key,
            api_base_url=self._base_url,
            max_results=count,
            search_depth="basic",
            include_raw_content=False,
            include_answer=False,
            include_images=False,
        )

    async def search(self, query: str, *, count: Optional[int] = None) -> list[WebSearchResult]:
        eff_count = count or self._count_default
        if eff_count != self._tool.max_results:
            self._tool = self._build_tool(eff_count)
        try:
            result: Any = await self._tool.ainvoke({"query": query})
        except Exception as exc:
            # TavilySearch raises ToolException ONLY on empty results — treat
            # that as "no hits", not a provider failure.
            if "no search results" in str(exc).lower():
                return []
            raise _translate_tavily_error(exc) from exc

        if isinstance(result, dict) and "error" in result and "results" not in result:
            raise _translate_tavily_error(result["error"])

        items = (result.get("results") if isinstance(result, dict) else None) or []
        out: list[WebSearchResult] = []
        for r in items:
            url = r.get("url")
            if not url:
                continue
            score = r.get("score")
            out.append(
                WebSearchResult(
                    title=r.get("title") or "",
                    url=url,
                    snippet=r.get("content") or "",
                    score=float(score) if isinstance(score, (int, float)) else None,
                )
            )
        return out
