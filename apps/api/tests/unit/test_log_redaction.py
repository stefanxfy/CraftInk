"""Unit tests for T154 / Phase 10 log redaction.

We assert the redaction filter handles every shape we care about:
JSON-style, header-style, bearer tokens, and the project-specific
``openai_api_key`` / ``anthropic_api_key`` settings env names.

We DO NOT exercise the stdlib ``logging`` plumbing itself — that's
covered by the integration smoke tests; here we only verify the
transformation function is sound.
"""
from __future__ import annotations

from app.observability.log_redaction import _redact_message


def test_redacts_json_style_api_key() -> None:
    src = 'connect: api_key="sk-live-abcdef0123456789"'
    out = _redact_message(src)
    assert "sk-live-abcdef0123456789" not in out
    assert "***" in out


def test_redacts_bearer_token_keeps_scheme() -> None:
    src = 'request headers: Authorization: Bearer eyJabc.xyz.123'
    out = _redact_message(src)
    assert "eyJabc.xyz.123" not in out
    assert "Bearer ***" in out


def test_redacts_openai_api_key_setting() -> None:
    src = "OPENAI_API_KEY=sk-prod-deadbeef"
    out = _redact_message(src)
    assert "sk-prod-deadbeef" not in out


def test_redacts_password_field() -> None:
    src = 'login attempt: username=alice password=hunter2 result=ok'
    out = _redact_message(src)
    assert "hunter2" not in out


def test_passes_through_non_sensitive_messages() -> None:
    src = 'GET /v1/article-tasks 200 in 35ms topic="RAG 综述"'
    assert _redact_message(src) == src


def test_handles_multiple_secrets_in_one_line() -> None:
    src = 'a=1 api_key=abc password=def status=ok'
    out = _redact_message(src)
    assert "abc" not in out
    assert "def" not in out
    assert "status=ok" in out  # non-secret fields survive