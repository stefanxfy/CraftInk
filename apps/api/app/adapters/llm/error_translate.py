"""LLM exceptions: canonical ``ProviderError`` + openai/httpx → ProviderError
translation (US5 refactor — Step 7 consolidation).

The langchain ``ChatOpenAI`` (and the openai SDK underneath) raise openai /
httpx exception types on failure. This module defines the project's
canonical ``ProviderError(code=...)`` and maps any openai / httpx / generic
exception to it:

  - ``AUTH_FAILED``        (401/403, ``AuthenticationError``)     — not retriable
  - ``RATE_LIMITED``       (429, ``RateLimitError``)              — retriable
  - ``TIMEOUT``            (``APITimeoutError`` / httpx timeout)  — retriable
  - ``PROVIDER_UNREACHABLE`` (``APIConnectionError`` / httpx network) — retriable
  - ``UPSTREAM_ERROR``     (5xx, ``InternalServerError``)         — retriable
  - ``UPSTREAM_BAD_REQUEST`` (other 4xx, ``BadRequestError``)    — not retriable
  - ``URL_NOT_ALLOWED``    (SSRF / loopback guard)               — not retriable

Connectivity (FR-022b) and the graph nodes catch ``ProviderError`` and read
``.code``, so the code strings here are the contract — they must match the
assertions in ``tests/unit/test_llm_connectivity.py``.
"""
from __future__ import annotations

import httpx
import openai


class ProviderError(RuntimeError):
    """Base class for LLM-side errors. Translated to FR-023 codes by the caller.

    Attributes:
        code: stable string identifier consumed by downstream logic
            (``AUTH_FAILED``, ``RATE_LIMITED``, ``TIMEOUT``,
            ``PROVIDER_UNREACHABLE``, ``UPSTREAM_ERROR``,
            ``UPSTREAM_BAD_REQUEST``, ``URL_NOT_ALLOWED``).
        retriable: whether the caller should retry (worker long-loop) or
            surface immediately (Save-dialog probe).
    """

    def __init__(self, message: str, *, code: str = "PROVIDER_ERROR", retriable: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.retriable = retriable


def translate_llm_error(exc: BaseException) -> ProviderError:
    """Map an openai/httpx/langchain exception to a ``ProviderError``.

    Order matters: the most specific types are matched first. Anything
    unmatched falls through to a generic retriable ``UPSTREAM_ERROR`` so a
    transient/unknown failure is retried rather than failing the task
    outright (mirrors the legacy openai_compatible ``last_exc`` fallback).
    """
    msg = _short(exc)

    # Auth — never retry.
    if isinstance(exc, openai.AuthenticationError):
        return ProviderError(f"AUTH_FAILED {msg}", code="AUTH_FAILED", retriable=False)

    # Rate limit — retry with backoff.
    if isinstance(exc, openai.RateLimitError):
        return ProviderError(f"RATE_LIMITED {msg}", code="RATE_LIMITED", retriable=True)

    # Timeout — retry.
    if isinstance(exc, openai.APITimeoutError):
        return ProviderError(f"TIMEOUT {msg}", code="TIMEOUT", retriable=True)
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(f"TIMEOUT {msg}", code="TIMEOUT", retriable=True)

    # Network / unreachable — retry.
    if isinstance(exc, openai.APIConnectionError):
        return ProviderError(f"PROVIDER_UNREACHABLE {msg}", code="PROVIDER_UNREACHABLE", retriable=True)
    if isinstance(exc, (httpx.ConnectError, httpx.NetworkError, httpx.RequestError)):
        return ProviderError(f"PROVIDER_UNREACHABLE {msg}", code="PROVIDER_UNREACHABLE", retriable=True)

    # Upstream HTTP status errors.
    if isinstance(exc, openai.InternalServerError):
        return ProviderError(f"UPSTREAM_ERROR {msg}", code="UPSTREAM_ERROR", retriable=True)
    if isinstance(exc, openai.BadRequestError):
        return ProviderError(f"UPSTREAM_BAD_REQUEST {msg}", code="UPSTREAM_BAD_REQUEST", retriable=False)

    # SSRF guard (connectivity pre-flight) — surface its own code if present.
    code = getattr(exc, "code", None)
    if code == "URL_NOT_ALLOWED":
        return ProviderError(f"URL_NOT_ALLOWED {msg}", code="URL_NOT_ALLOWED", retriable=False)

    # Generic openai error — be conservative: retriable so the graph can
    # retry, matching the legacy provider's behaviour for unknown APIError.
    if isinstance(exc, openai.APIError):
        return ProviderError(f"UPSTREAM_ERROR {msg}", code="UPSTREAM_ERROR", retriable=True)

    # Unmatched — default to retriable upstream error rather than crashing the
    # caller with a raw exception it cannot classify.
    return ProviderError(f"UPSTREAM_ERROR {msg}", code="UPSTREAM_ERROR", retriable=True)


def _short(exc: BaseException) -> str:
    """One-line diagnostic: type + message, bounded so logs stay readable."""
    text = str(exc) or exc.__class__.__name__
    return f"{exc.__class__.__name__}: {text[:200]}"


__all__ = ["translate_llm_error"]
