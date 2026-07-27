"""Web search port — provider-agnostic search interface.

All web search adapters (Bocha / Tavily / future) implement ``WebSearchPort``.
The orchestrator (Step 3) calls ``search`` on each adapter in failover order.

Returns structured ``WebSearchResult`` (not a formatted string) so the result
can feed both the agent context (formatted as text at the seam) and the US5
citation tracking (URL/title).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class WebSearchResult:
    """One normalized search hit. Provider response shapes collapse to this."""

    title: str
    url: str
    snippet: str  # summary / content excerpt
    site_name: Optional[str] = None
    score: Optional[float] = None  # relevance 0..1 if the provider gives one
    published_at: Optional[str] = None  # ISO datetime string if available


@runtime_checkable
class WebSearchPort(Protocol):
    """Provider-agnostic web search.

    ``count`` overrides the provider config's ``count_default``. Implementations
    raise ``WebSearchError`` on failure so the orchestrator can drive failover
    by the error's ``retriable`` flag.
    """

    async def search(self, query: str, *, count: Optional[int] = None) -> list[WebSearchResult]:
        ...


__all__ = ["WebSearchResult", "WebSearchPort"]
