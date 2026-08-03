"""ConnectivityTester — pre-save URL+API key liveness probe (T136 / FR-022b / FR-023).

Independent of the persisted ``LlmProviderConfig`` so it can be exercised
without going through the HTTP stack. The route layer (``routes/llm_providers.py``)
and the ``TestConnectionCommand`` both delegate here so the FR-023 error
codes (``URL_NOT_ALLOWED``, ``AUTH_FAILED``, ``TIMEOUT``) are emitted from
exactly one place.

Design notes:
    * URL safety check uses the shared :class:`UrlSafetyGuard` so SSRF
      protection cannot drift between the request body validator and the
      tester (D-09 / FR-022b / FR-008).
    * The probe builds the langchain ``ChatOpenAI`` via
      ``factory.build_chat_model`` and issues a tiny ``ainvoke`` ("ping",
      4-token cap) — no separate ``provider.ping()`` method now that the
      provider is a langchain ``BaseChatModel``.
    * Exception classification: pre-translated ``ProviderError`` (from
      stubs) → its ``.code``; openai/httpx transport errors →
      :func:`translate_llm_error`; ``asyncio.TimeoutError`` → ``TIMEOUT``;
      anything else unknown → ``PROVIDER_UNREACHABLE`` (preserves the
      legacy contract exercised by ``test_unknown_exception_becomes_provider_unreachable``).
    * No retries: the user wants immediate feedback on the Save dialog.
      Retries live in the long-running worker task instead.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

import httpx
import openai

from app.adapters.llm.error_translate import ProviderError, translate_llm_error
from app.adapters.llm.factory import LlmProviderFactory
from app.domain.llm.provider_config import LlmProviderConfig
from app.domain.shared.errors import SecurityError, ValidationError
from app.infrastructure.security.url_guard import UrlSafetyGuard

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConnectivityResult:
    """Outcome of a probe. ``ok=True`` ⇒ ``code`` is ``"OK"``."""

    ok: bool
    code: str  # OK / URL_NOT_ALLOWED / AUTH_FAILED / TIMEOUT / UPSTREAM_ERROR / PROVIDER_UNREACHABLE
    message: str
    elapsed_ms: int = 0


class ConnectivityTester:
    """Stateless connectivity probe (T136).

    Construct once and reuse; the factory + cipher are cheap. The hot path
    is the HTTP route (``POST /v1/llm-providers/{id}/test``).
    """

    def __init__(
        self,
        *,
        factory: LlmProviderFactory | None = None,
        url_guard: UrlSafetyGuard | None = None,
    ) -> None:
        self._factory = factory or LlmProviderFactory()
        self._url_guard = url_guard or UrlSafetyGuard()

    async def test_config(self, config: LlmProviderConfig) -> ConnectivityResult:
        """Probe a fully-formed config.

        Performs URL safety first (no network I/O) so SSRF is rejected
        before we ever open a socket to the user's base_url.
        """
        try:
            self._url_guard.validate(
                config.base_url,
                allow_private_network=config.allow_private_network,
            )
        except SecurityError as exc:
            return ConnectivityResult(
                ok=False,
                code="URL_NOT_ALLOWED",
                message=str(exc),
            )

        t0 = time.perf_counter()
        try:
            # ``skip_http_log=True`` so the probe's 4-token "ping" does NOT
            # write a line to ``var/log/llm-http.log`` — mirrors the
            # existing convention where the probe is excluded from the
            # LangChain-callback ``llm-calls.log`` by virtue of not
            # passing ``config={"callbacks": ...}`` to ainvoke.
            model = self._factory.build_chat_model(
                config,
                skip_http_log=True,
            )
        except (ValueError, SecurityError, ValidationError) as exc:
            return ConnectivityResult(
                ok=False,
                code="URL_NOT_ALLOWED" if isinstance(exc, SecurityError) else "BAD_CONFIG",
                message=str(exc),
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )

        # Tiny ping: cap at 4 output tokens. ``bind`` flows max_tokens into
        # the invoke so the probe is cheap on every provider.
        ping = model.bind(max_tokens=4)
        from langchain_core.messages import HumanMessage

        try:
            try:
                await asyncio.wait_for(
                    ping.ainvoke([HumanMessage(content="ping")]),
                    timeout=max(1, config.text_settings()["timeout_seconds"]),
                )
            except asyncio.TimeoutError:
                return ConnectivityResult(
                    ok=False,
                    code="TIMEOUT",
                    message=f"ping exceeded {config.text_settings()['timeout_seconds']}s",
                    elapsed_ms=int((time.perf_counter() - t0) * 1000),
                )
        except ProviderError as exc:
            # Pre-translated (test stubs raise ProviderError directly) or a
            # node-layer translation re-raised — honour its code verbatim.
            return ConnectivityResult(
                ok=False,
                code=exc.code,
                message=str(exc),
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )
        except (openai.APIError, httpx.HTTPError) as exc:
            # Real transport error from the openai SDK / httpx.
            pe = translate_llm_error(exc)
            return ConnectivityResult(
                ok=False,
                code=pe.code,
                message=str(pe),
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )
        except Exception as exc:  # noqa: BLE001 — unknown → PROVIDER_UNREACHABLE
            logger.warning("connectivity test: unexpected error: %s", exc)
            return ConnectivityResult(
                ok=False,
                code="PROVIDER_UNREACHABLE",
                message=f"{type(exc).__name__}: {exc}",
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return ConnectivityResult(ok=True, code="OK", message="ping ok", elapsed_ms=elapsed_ms)


__all__ = ["ConnectivityResult", "ConnectivityTester"]