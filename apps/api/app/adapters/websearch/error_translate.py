"""Web search exceptions — canonical ``WebSearchError`` + httpx → WebSearchError.

Mirrors ``app/adapters/llm/error_translate.py``'s ProviderError/retriable model.
The orchestrator (Step 3) reads ``.retriable`` to drive failover: retriable
errors retry in-provider a few times then cut to the next enabled provider;
non-retriable errors cut immediately.

Code contract (stable strings consumed by the orchestrator + tests):
  - ``AUTH_FAILED``            (401/403)        — not retriable
  - ``RATE_LIMITED``           (429)            — retriable
  - ``TIMEOUT``                                 — retriable
  - ``PROVIDER_UNREACHABLE``   (network)        — retriable
  - ``UPSTREAM_ERROR``         (5xx / bocha code!=200) — retriable
  - ``UPSTREAM_BAD_REQUEST``   (other 4xx)      — not retriable
"""
from __future__ import annotations

import httpx


class WebSearchError(RuntimeError):
    """Base class for web-search-side errors.

    Attributes:
        code: stable string identifier (see module docstring).
        retriable: whether the orchestrator should retry in-provider before
            cutting to the next provider.
    """

    def __init__(self, message: str, *, code: str = "WEB_SEARCH_ERROR", retriable: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.retriable = retriable


def translate_web_search_error(exc: BaseException) -> WebSearchError:
    """Map an httpx exception (or anything raised out of an adapter) to a
    ``WebSearchError``. Order: HTTPStatusError by status first, then timeout,
    then generic network, then a conservative retriable default.
    """
    msg = f"{exc.__class__.__name__}: {str(exc)[:200]}"

    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in (401, 403):
            return WebSearchError(f"AUTH_FAILED {msg}", code="AUTH_FAILED", retriable=False)
        if status == 429:
            return WebSearchError(f"RATE_LIMITED {msg}", code="RATE_LIMITED", retriable=True)
        if 500 <= status < 600:
            return WebSearchError(f"UPSTREAM_ERROR {msg}", code="UPSTREAM_ERROR", retriable=True)
        if 400 <= status < 500:
            return WebSearchError(
                f"UPSTREAM_BAD_REQUEST {msg}", code="UPSTREAM_BAD_REQUEST", retriable=False
            )
        return WebSearchError(f"UPSTREAM_ERROR {msg}", code="UPSTREAM_ERROR", retriable=True)

    if isinstance(exc, httpx.TimeoutException):
        return WebSearchError(f"TIMEOUT {msg}", code="TIMEOUT", retriable=True)
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError, httpx.RequestError)):
        return WebSearchError(
            f"PROVIDER_UNREACHABLE {msg}", code="PROVIDER_UNREACHABLE", retriable=True
        )

    # Unmatched — default to retriable so the orchestrator can fail over
    # rather than crashing the write with a raw exception it can't classify.
    return WebSearchError(f"UPSTREAM_ERROR {msg}", code="UPSTREAM_ERROR", retriable=True)


__all__ = ["WebSearchError", "translate_web_search_error"]
