"""Unit tests for ``OpenAiCompatibleProvider.generate``.

Pins the per-instance defaults (``max_tokens``, ``thinking_enabled``)
wired by :class:`LlmProviderFactory` so admin-configured values reach
the upstream ``chat/completions`` body. Before this change
LangGraph nodes (which build ``GenerationRequest`` without explicit
``max_tokens`` / ``thinking``) silently fell back to the
``GenerationRequest`` dataclass defaults — the same bug that left the
2026-07-20 GLM rewrite run truncated at ``finish_reason=length``.

We don't open real sockets. ``httpx.MockTransport`` hands the request
to a lambda that captures ``request.content`` so we can assert the
*exact* body bytes that would have been sent.
"""
from __future__ import annotations

import json

import httpx
import pytest

from app.adapters.llm.base import GenerationRequest
from app.adapters.llm.openai_compatible import OpenAiCompatibleProvider


def _ok_response(content: str = "ok") -> dict:
    return {
        "choices": [
            {
                "index": 0,
                "message": {"content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _make_provider(*, max_tokens: int | None, thinking_enabled: bool) -> tuple[OpenAiCompatibleProvider, list[dict]]:
    """Build a provider whose first ``/chat/completions`` body lands in ``captured``."""
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, json=_ok_response())

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(base_url="https://api.test/v1", transport=transport)
    provider = OpenAiCompatibleProvider(
        name="test",
        model="m",
        base_url="https://api.test/v1",
        api_key="",  # skip Authorization header in tests
        client=client,
        max_tokens=max_tokens,
        thinking_enabled=thinking_enabled,
    )
    return provider, captured


# ------------------------------------------------------------------
# max_tokens injection
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_inherits_provider_max_tokens_when_caller_omits() -> None:
    """The headline bug fix — caller omits max_tokens, the configured
    instance value still reaches the upstream body (was: silently
    replaced with 2048)."""
    provider, captured = _make_provider(max_tokens=8192, thinking_enabled=False)
    await provider.generate(GenerationRequest(user_prompt="hi"))
    await provider.aclose()
    assert captured, "no request was made"
    assert captured[0]["max_tokens"] == 8192


@pytest.mark.asyncio
async def test_request_uses_caller_max_tokens_when_explicit() -> None:
    """Per-request override must win over the instance default — operators
    sometimes need a one-off budget on a hot-path node."""
    provider, captured = _make_provider(max_tokens=8192, thinking_enabled=False)
    await provider.generate(GenerationRequest(user_prompt="hi", max_tokens=512))
    await provider.aclose()
    assert captured[0]["max_tokens"] == 512


@pytest.mark.asyncio
async def test_request_falls_back_to_2048_when_neither_caller_nor_instance_sets_max_tokens() -> None:
    """Last-resort floor keeps the upstream body valid for direct
    provider construction (e.g. one-off scripts) without a configured
    instance value."""
    provider, captured = _make_provider(max_tokens=None, thinking_enabled=False)
    await provider.generate(GenerationRequest(user_prompt="hi"))
    await provider.aclose()
    assert captured[0]["max_tokens"] == 2048


# ------------------------------------------------------------------
# thinking toggle injection
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_emits_thinking_enabled_when_provider_default_is_true() -> None:
    """Default behavior after this fix: providers with reasoning models
    get the CoT field without the caller having to know about it.
    Matches the user's "默认开启thinking" requirement."""
    provider, captured = _make_provider(max_tokens=2048, thinking_enabled=True)
    await provider.generate(GenerationRequest(user_prompt="hi"))
    await provider.aclose()
    assert captured[0].get("thinking") == {"type": "enabled"}


@pytest.mark.asyncio
async def test_request_omits_thinking_field_when_provider_default_is_false() -> None:
    """Admin opt-out: thinking off at config level → field absent from
    the body, never silently coerced to disabled (matters for non-GLM
    providers that 400 on the field)."""
    provider, captured = _make_provider(max_tokens=2048, thinking_enabled=False)
    await provider.generate(GenerationRequest(user_prompt="hi"))
    await provider.aclose()
    assert "thinking" not in captured[0]


@pytest.mark.asyncio
async def test_request_honors_explicit_thinking_override() -> None:
    """Caller can opt out per-request even if the provider default is ON
    (e.g. a one-off non-reasoning call against a reasoning-model config)."""
    provider, captured = _make_provider(max_tokens=2048, thinking_enabled=True)
    await provider.generate(GenerationRequest(user_prompt="hi", thinking={"type": "disabled"}))
    await provider.aclose()
    assert captured[0]["thinking"] == {"type": "disabled"}


# ------------------------------------------------------------------
# Diagnostic logging on transport failure
# ------------------------------------------------------------------
#
# Regression guard: the pre-fix ``error=%s`` log line showed an empty
# string for ``httpx.ConnectError("")`` and friends (TCP-level refusal
# with no protocol message), so a 3-attempt outage in 2026-07-20 was
# totally opaque in worker logs. The fix surfaced ``exc_type`` /
# ``url`` / ``elapsed_ms`` / ``exc_repr`` so operators can see what the
# upstream actually did. Pin the contract here.


@pytest.mark.asyncio
async def test_transport_failure_logs_exc_type_and_url(caplog) -> None:
    """An httpx RequestError (e.g. ConnectError on a closed port) must
    produce a log line that names the exception type and includes the
    intended URL — without that the 3-retry loop is invisible."""
    import logging

    caplog.set_level(logging.WARNING, logger="app.adapters.llm.openai_compatible")

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("", request=request)

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(base_url="https://api.test/v1", transport=transport)
    provider = OpenAiCompatibleProvider(
        name="test", model="m",
        base_url="https://api.test/v1", api_key="",
        client=client, max_retries=0,  # single attempt → no 3-line spam
    )
    with pytest.raises(Exception):  # ProviderError or any wrapped outcome
        await provider.generate(GenerationRequest(user_prompt="hi"))
    await provider.aclose()

    # The retry-warning log line is the one operators see on every attempt.
    warning_lines = [
        r for r in caplog.records
        if r.levelno >= logging.WARNING and "LLM request failed" in r.getMessage()
    ]
    assert warning_lines, "no LLM request-failed log was emitted"
    msg = warning_lines[0].getMessage()
    assert "exc_type=ConnectError" in msg, (
        f"log line missing exception type, got: {msg}"
    )
    assert "url=" in msg and "elapsed_ms=" in msg, (
        f"log line missing URL/elapsed, got: {msg}"
    )
    assert "exc_repr=ConnectError" in msg, (
        f"log line missing exc_repr, got: {msg}"
    )


# The three tests below pin the diagnostic contract on the *other*
# except branches (``RateLimitError``, ``AuthenticationError``,
# ``OpenAIError``). Today those branches are unreachable because we
# call httpx directly rather than through the openai SDK; the value
# here is that when (not if) the provider is migrated to the SDK,
# the log shape is already consistent with the transport branch.


def _make_provider_with_reraise(
    *, max_tokens: int | None, thinking_enabled: bool, max_retries: int,
    exc_to_raise: BaseException,
) -> tuple[OpenAiCompatibleProvider, "list[BaseException]"]:
    raised: list[BaseException] = []

    def handler(request: httpx.Request) -> httpx.Response:
        raised.append(exc_to_raise)
        raise exc_to_raise

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(base_url="https://api.test/v1", transport=transport)
    provider = OpenAiCompatibleProvider(
        name="test", model="m",
        base_url="https://api.test/v1", api_key="",
        client=client,
        max_tokens=max_tokens, thinking_enabled=thinking_enabled,
        max_retries=max_retries,
    )
    return provider, raised


@pytest.mark.asyncio
async def test_rate_limited_log_carries_diag(caplog) -> None:
    """RateLimitError branch must log the same diagnostic suffix as the
    transport branch — empty ``str(exc)`` would re-create the 2026-07-20
    opaque-log problem on a 429 outage."""
    from openai import RateLimitError

    import logging
    caplog.set_level(logging.WARNING, logger="app.adapters.llm.openai_compatible")

    req = httpx.Request("POST", "https://api.test/v1/chat/completions")
    resp = httpx.Response(429, request=req)
    # openai 2.x: ``RateLimitError`` takes ``response=`` (the
    # ``request=`` kwarg was removed). The provider's diagnostic
    # helper reaches the request via ``exc.response.request``.
    err = RateLimitError("rate-limited", response=resp, body=None)
    provider, _ = _make_provider_with_reraise(
        max_tokens=2048, thinking_enabled=False, max_retries=0, exc_to_raise=err,
    )
    with pytest.raises(Exception):
        await provider.generate(GenerationRequest(user_prompt="hi"))
    await provider.aclose()

    msgs = [r.getMessage() for r in caplog.records
            if "rate_limited" in r.getMessage()]
    assert msgs, "no rate_limited log was emitted"
    assert any("exc_type=RateLimitError" in m for m in msgs)
    assert any("url=https://api.test/v1/chat/completions" in m for m in msgs)
    assert any("exc_repr=" in m and "rate-limited" in m for m in msgs)


@pytest.mark.asyncio
async def test_auth_failed_log_carries_diag(caplog) -> None:
    """AuthenticationError branch: no retry, just one ERROR log + raise.
    The diag must still surface — auth failures are usually the most
    urgent log line in the operator's day."""
    from openai import AuthenticationError

    import logging
    caplog.set_level(logging.ERROR, logger="app.adapters.llm.openai_compatible")

    req = httpx.Request("POST", "https://api.test/v1/chat/completions")
    resp = httpx.Response(401, request=req)
    err = AuthenticationError("invalid api key", response=resp, body=None)
    provider, _ = _make_provider_with_reraise(
        max_tokens=2048, thinking_enabled=False, max_retries=0, exc_to_raise=err,
    )
    with pytest.raises(Exception):
        await provider.generate(GenerationRequest(user_prompt="hi"))
    await provider.aclose()

    msgs = [r.getMessage() for r in caplog.records
            if "auth_failed" in r.getMessage()]
    assert msgs, "no auth_failed log was emitted"
    assert any("exc_type=AuthenticationError" in m for m in msgs)
    assert any("url=https://api.test/v1/chat/completions" in m for m in msgs)


@pytest.mark.asyncio
async def test_openai_error_log_carries_diag(caplog) -> None:
    """Generic OpenAIError (catch-all) branch: ERROR log + raise. Same
    diag contract so we never see another opaque ``error=`` line."""
    from openai import APIError

    import logging
    caplog.set_level(logging.ERROR, logger="app.adapters.llm.openai_compatible")

    req = httpx.Request("POST", "https://api.test/v1/chat/completions")
    # ``APIError`` (base class) still takes ``request`` positionally in
    # openai 2.x — used by SDK-level errors that don't have a status.
    err = APIError("upstream broke", req, body=None)
    provider, _ = _make_provider_with_reraise(
        max_tokens=2048, thinking_enabled=False, max_retries=0, exc_to_raise=err,
    )
    with pytest.raises(Exception):
        await provider.generate(GenerationRequest(user_prompt="hi"))
    await provider.aclose()

    msgs = [r.getMessage() for r in caplog.records
            if "provider_error" in r.getMessage()]
    assert msgs, "no provider_error log was emitted"
    assert any("exc_type=APIError" in m for m in msgs)
    assert any("url=https://api.test/v1/chat/completions" in m for m in msgs)
