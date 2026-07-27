"""Bocha web search adapter (reference: official @tool example).

Kernel mirrors the official Bocha example (POST ``api.bochaai.com/v1/web-search``,
parse ``data.webPages.value[]``), adapted for craftInk:
  * ``httpx.AsyncClient`` (async) instead of ``requests``;
  * api key decrypted from the stored config, not a hardcoded constant;
  * returns ``list[WebSearchResult]`` (structured) instead of a formatted
    string — so the result can feed the agent context AND US5 citation tracking;
  * raises ``WebSearchError`` on failure (so the orchestrator can fail over).
"""
from __future__ import annotations

import logging
from typing import Optional

import httpx

from app.adapters.websearch.error_translate import WebSearchError, translate_web_search_error
from app.application.ports.web_search import WebSearchPort, WebSearchResult

logger = logging.getLogger(__name__)

_SEARCH_PATH = "/v1/web-search"


class BochaWebSearchAdapter(WebSearchPort):
    """Bocha AI search (api.bochaai.com). Response is Bing-compatible."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout_seconds: int = 30,
        freshness: Optional[str] = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._freshness = freshness

    async def search(self, query: str, *, count: Optional[int] = None) -> list[WebSearchResult]:
        payload: dict = {
            "query": query,
            "count": count or 8,
            "summary": True,
        }
        if self._freshness:
            payload["freshness"] = self._freshness
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self._base_url}{_SEARCH_PATH}"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise translate_web_search_error(exc) from exc

        if resp.status_code >= 400:
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise translate_web_search_error(exc) from exc

        body = resp.json()
        # Bocha wraps results in {code, data, msg}; code != 200 means the API
        # itself rejected the call (bad key / quota / malformed) even though
        # HTTP was 200.
        if body.get("code") != 200 or not body.get("data"):
            msg = body.get("msg") or "bocha returned non-success code"
            raise WebSearchError(
                f"bocha search failed: {msg}", code="UPSTREAM_ERROR", retriable=True
            )

        pages = ((body.get("data") or {}).get("webPages") or {}).get("value") or []
        results: list[WebSearchResult] = []
        for p in pages:
            link = p.get("url")
            if not link:
                continue
            results.append(
                WebSearchResult(
                    title=p.get("name") or "",
                    url=link,
                    snippet=p.get("summary") or p.get("snippet") or "",
                    site_name=p.get("siteName"),
                    published_at=p.get("dateLastCrawled"),
                )
            )
        return results
