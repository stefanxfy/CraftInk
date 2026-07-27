"""WebSearchOrchestrator — failover across enabled providers.

Walks the active provider configs in ascending ``priority`` (0 = default /
highest). The first provider that returns wins. On ``WebSearchError``:
  * retriable (rate-limit / timeout / network / 5xx) — retry in-provider up to
    ``max_retries_per_provider`` times, then fall through to the next provider;
  * non-retriable (auth / bad request) — cut to the next provider immediately.

If every enabled provider fails, raises ``WebSearchError(ALL_PROVIDERS_FAILED)``.

Pure logic: takes a ``configs`` list + a factory (any object with
``.build(config) -> WebSearchPort``); the caller (the LangGraph seam) loads
configs from the DB. Keeps this unit-testable without a session.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from app.adapters.websearch.error_translate import WebSearchError
from app.application.ports.web_search import WebSearchResult
from app.domain.websearch.search_provider_config import WebSearchProviderConfig

logger = logging.getLogger(__name__)


class WebSearchOrchestrator:
    def __init__(
        self,
        configs: list[WebSearchProviderConfig],
        factory: Any,
        *,
        max_retries_per_provider: int = 2,
    ) -> None:
        # Failover order: priority asc, then created_at asc as a stable tiebreaker
        # so two same-priority providers have a deterministic order.
        self._configs = sorted(
            (c for c in configs if c.is_active),
            key=lambda c: (c.priority, c.created_at),
        )
        self._factory = factory
        self._max_retries = max_retries_per_provider

    @property
    def provider_names_in_order(self) -> list[str]:
        """Failover chain, for logging / observability."""
        return [c.display_name for c in self._configs]

    async def search(self, query: str, *, count: Optional[int] = None) -> list[WebSearchResult]:
        if not self._configs:
            raise WebSearchError(
                "no active web search provider configured",
                code="NO_PROVIDER",
                retriable=False,
            )
        failures: list[tuple[str, str]] = []
        for cfg in self._configs:
            try:
                adapter = self._factory.build(cfg)
                return await self._search_with_retry(adapter, query, count or cfg.count_default)
            except WebSearchError as exc:
                failures.append((cfg.display_name, exc.code))
                logger.warning(
                    "web search provider %s failed (code=%s retriable=%s); failing over",
                    cfg.display_name, exc.code, exc.retriable,
                )
                continue
        raise WebSearchError(
            f"all web search providers failed: {failures}",
            code="ALL_PROVIDERS_FAILED",
            retriable=False,
        )

    async def _search_with_retry(
        self, adapter: Any, query: str, count: int,
    ) -> list[WebSearchResult]:
        last_exc: Optional[WebSearchError] = None
        for attempt in range(self._max_retries + 1):
            try:
                return await adapter.search(query, count=count)
            except WebSearchError as exc:
                last_exc = exc
                if not exc.retriable:
                    raise  # retrying auth/bad-request won't help — cut immediately
                logger.info(
                    "web search retriable failure (attempt %d/%d): %s",
                    attempt + 1, self._max_retries + 1, exc.code,
                )
        assert last_exc is not None
        raise last_exc


__all__ = ["WebSearchOrchestrator"]
