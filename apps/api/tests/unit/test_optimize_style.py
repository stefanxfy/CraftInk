"""Unit tests for ``OptimizeStyleHandler`` (Step 10 / 2026-07-29 reversal).

Coverage targets:
  1. Input validation (5 paths) — empty style_name, empty current_description,
     empty user_input_text, max_tokens below 64, max_tokens above 8192.
  2. Happy path — handler returns a StyleDescription whose ``as_prompt()``
     matches the LLM reply verbatim (no structured-output parse).
  3. Empty LLM reply — ``ValidationError`` (NOT 500 / silent empty).
  4. LLM transport error — translated to ``ValidationError`` with a
     ``code`` in ``details`` (no raw exception bubbles).
  5. The handler NEVER touches a repository — pure computation.
  6. ``ThinkingTrue`` with no preset degrades to the legacy GLM "enabled"
     payload (forward compat with call sites that don't pass preset_key).
  7. ``ThinkingFalse`` always emits ``{"type":"disabled"}`` regardless of
     preset (the universal-off escape hatch).
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.application.commands.optimize_style import (
    OptimizeStyleCommand,
    OptimizeStyleHandler,
    StyleDescription,
)
from app.domain.shared.errors import ValidationError


class _FakeMsg:
    """Fake AIMessage — only ``content`` is read by the handler."""

    def __init__(self, content: Any) -> None:
        self.content = content


class _RecordingChatModel:
    """Fake chat model that records the bind kwargs and returns scripted
    AIMessage replies. The test can mutate ``self.next_content`` to
    simulate a different LLM reply on the next call."""

    def __init__(self, next_content: str = "优化后的风格描述") -> None:
        self.next_content = next_content
        self.bind_kwargs: dict | None = None
        self.calls: int = 0
        self.last_metadata: dict | None = None

    def bind(self, **kwargs: Any) -> "_RecordingChatModel":
        # Snapshot for the assertion; the handler ``bind``s then ``ainvoke``s
        # against the same instance, so this lets the test see what the
        # handler decided.
        self.bind_kwargs = kwargs
        return self

    async def ainvoke(
        self,
        messages: list,
        config: dict | None = None,
    ) -> _FakeMsg:
        self.calls += 1
        if config is not None:
            self.last_metadata = (config.get("metadata") or {}).copy()
        return _FakeMsg(self.next_content)


class _BoomChatModel:
    """Fake chat model that raises a transport error on ainvoke."""

    def bind(self, **kwargs: Any) -> "_BoomChatModel":
        return self

    async def ainvoke(self, messages, config=None):
        # Simulate an HTTP transport error so the handler's
        # ``translate_llm_error`` path fires.
        import httpx

        raise httpx.ConnectError("provider unreachable")


# ---------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------


def test_empty_user_input_text_raises() -> None:
    h = OptimizeStyleHandler(_RecordingChatModel())
    with pytest.raises(ValidationError, match="user_input_text"):
        asyncio.run(
            h.handle(
                OptimizeStyleCommand(
                    style_name="s",
                    current_description="d",
                    user_input_text="",
                )
            )
        )


def test_empty_current_description_raises() -> None:
    h = OptimizeStyleHandler(_RecordingChatModel())
    with pytest.raises(ValidationError, match="current_description"):
        asyncio.run(
            h.handle(
                OptimizeStyleCommand(
                    style_name="s",
                    current_description="",
                    user_input_text="h",
                )
            )
        )


def test_empty_style_name_raises() -> None:
    h = OptimizeStyleHandler(_RecordingChatModel())
    with pytest.raises(ValidationError, match="style_name"):
        asyncio.run(
            h.handle(
                OptimizeStyleCommand(
                    style_name="",
                    current_description="d",
                    user_input_text="h",
                )
            )
        )


def test_max_tokens_below_floor_raises() -> None:
    h = OptimizeStyleHandler(_RecordingChatModel())
    with pytest.raises(ValidationError, match="max_tokens"):
        asyncio.run(
            h.handle(
                OptimizeStyleCommand(
                    style_name="s",
                    current_description="d",
                    user_input_text="h",
                    max_tokens=63,
                )
            )
        )


def test_max_tokens_above_ceiling_raises() -> None:
    h = OptimizeStyleHandler(_RecordingChatModel())
    with pytest.raises(ValidationError, match="max_tokens"):
        asyncio.run(
            h.handle(
                OptimizeStyleCommand(
                    style_name="s",
                    current_description="d",
                    user_input_text="h",
                    max_tokens=8193,
                )
            )
        )


# ---------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------


def test_happy_path_returns_llm_reply_verbatim() -> None:
    """The free-form Markdown contract: the handler carries the LLM
    reply into ``StyleDescription.raw`` without structured-output parse.
    """
    fake = _RecordingChatModel(next_content="新风格:简洁、克制、有冲击力。")
    h = OptimizeStyleHandler(fake)

    desc = asyncio.run(
        h.handle(
            OptimizeStyleCommand(
                style_name="技术派",
                current_description="原风格: 偏长、铺陈。",
                user_input_text="压缩到 80 字以内, 句式更短。",
            )
        )
    )

    assert isinstance(desc, StyleDescription)
    assert desc.as_prompt() == "新风格:简洁、克制、有冲击力。"
    assert fake.calls == 1


def test_happy_path_passes_temperature_and_max_tokens() -> None:
    """The handler binds max_tokens + temperature=0.3 — these are the
    two invoke-level kwargs that survive the wire format for every
    OpenAI-API-compatible provider."""
    fake = _RecordingChatModel()
    h = OptimizeStyleHandler(fake)

    asyncio.run(
        h.handle(
            OptimizeStyleCommand(
                style_name="技术派",
                current_description="d",
                user_input_text="h",
                max_tokens=1024,
            )
        )
    )
    assert fake.bind_kwargs is not None
    assert fake.bind_kwargs["max_tokens"] == 1024
    assert fake.bind_kwargs["temperature"] == 0.3


def test_happy_path_threads_metadata_for_audit_log() -> None:
    """The metadata block is the canonical channel the LlmCallLogger
    reads for craftink_run_id / craftink_node_name — see
    extract_style.py:178-186 for the contract. The handler must
    thread both, with optimize_style as the node name (so the audit
    log can distinguish optimize calls from extract calls)."""
    fake = _RecordingChatModel()
    h = OptimizeStyleHandler(fake)

    asyncio.run(
        h.handle(
            OptimizeStyleCommand(
                style_name="技术派",
                current_description="d",
                user_input_text="h",
            )
        )
    )
    assert fake.last_metadata is not None
    assert fake.last_metadata["craftink_node_name"] == "optimize_style"
    assert fake.last_metadata["craftink_run_id"] == "optimize:技术派"
    # craftink_http_trace_id is minted per-call (UUID hex), so we only
    # assert it's a 32-char hex string.
    assert isinstance(fake.last_metadata["craftink_http_trace_id"], str)
    assert len(fake.last_metadata["craftink_http_trace_id"]) == 32


# ---------------------------------------------------------------------
# Empty / failure paths
# ---------------------------------------------------------------------


def test_empty_llm_reply_raises() -> None:
    """Empty LLM replies MUST raise ValidationError, NOT silently produce
    a blank style description. The route maps this to HTTP 422 so the
    frontend can show "AI 返回为空, 请重试" instead of letting the user
    save "" as a new version."""
    fake = _RecordingChatModel(next_content="")
    h = OptimizeStyleHandler(fake)

    with pytest.raises(ValidationError, match="empty"):
        asyncio.run(
            h.handle(
                OptimizeStyleCommand(
                    style_name="技术派",
                    current_description="d",
                    user_input_text="h",
                )
            )
        )


def test_whitespace_llm_reply_raises() -> None:
    """A reply of spaces-only is also empty-after-strip — same fire."""
    fake = _RecordingChatModel(next_content="   \n  ")
    h = OptimizeStyleHandler(fake)

    with pytest.raises(ValidationError, match="empty"):
        asyncio.run(
            h.handle(
                OptimizeStyleCommand(
                    style_name="技术派",
                    current_description="d",
                    user_input_text="h",
                )
            )
        )


def test_transport_error_is_translated() -> None:
    """A transport error from the LLM provider must translate to 422
    with a ``code`` field, NOT a raw httpx exception leaking out."""
    h = OptimizeStyleHandler(_BoomChatModel())

    with pytest.raises(ValidationError) as exc_info:
        asyncio.run(
            h.handle(
                OptimizeStyleCommand(
                    style_name="技术派",
                    current_description="d",
                    user_input_text="h",
                )
            )
        )
    # translate_llm_error populates ``details["code"]``; the handler
    # passes it through as-is.
    assert "code" in (exc_info.value.details or {})


# ---------------------------------------------------------------------
# Thinking payload
# ---------------------------------------------------------------------


def test_thinking_off_payload_is_universal_disabled() -> None:
    """``enable_thinking=False`` must always emit ``{"type":"disabled"}``
    regardless of preset — this is the contract every preset recognises
    as the universal-off escape hatch."""
    fake = _RecordingChatModel()
    h = OptimizeStyleHandler(fake)

    asyncio.run(
        h.handle(
            OptimizeStyleCommand(
                style_name="s",
                current_description="d",
                user_input_text="h",
                enable_thinking=False,
                preset_key="MiniMax",  # would normally override to "adaptive"
            )
        )
    )
    assert fake.bind_kwargs is not None
    assert fake.bind_kwargs["extra_body"]["thinking"] == {"type": "disabled"}


def test_thinking_on_unknown_preset_degrades_to_glm_enabled() -> None:
    """``enable_thinking=True`` with no preset (CUSTOM / unset) degrades
    to the legacy GLM "{type: enabled}" payload so callers that don't
    pass preset_key keep working."""
    fake = _RecordingChatModel()
    h = OptimizeStyleHandler(fake)

    asyncio.run(
        h.handle(
            OptimizeStyleCommand(
                style_name="s",
                current_description="d",
                user_input_text="h",
                enable_thinking=True,
                preset_key=None,
            )
        )
    )
    assert fake.bind_kwargs is not None
    assert fake.bind_kwargs["extra_body"]["thinking"] == {"type": "enabled"}


def test_thinking_none_omits_extra_body() -> None:
    """``enable_thinking=None`` (the default) does NOT pass ``extra_body``
    at all — the chat model already has the provider-config-level
    preset baked in, so a per-request override would conflict."""
    fake = _RecordingChatModel()
    h = OptimizeStyleHandler(fake)

    asyncio.run(
        h.handle(
            OptimizeStyleCommand(
                style_name="s",
                current_description="d",
                user_input_text="h",
                enable_thinking=None,
            )
        )
    )
    assert fake.bind_kwargs is not None
    assert "extra_body" not in fake.bind_kwargs


# ---------------------------------------------------------------------
# Pure-computation contract
# ---------------------------------------------------------------------


def test_handler_does_not_touch_repositories() -> None:
    """The handler is pure computation — no repository, no event, no
    I/O beyond the LLM call. This test pins that contract by asserting
    the handler signature has no repository attribute and never
    instantiates one inside ``handle``.

    The grep-style assertion is fragile in Python's dynamic world, but
    it's the simplest non-intrusive way to make the contract greppable
    for code review — anyone adding self._style_repo = style_repo to
    the constructor will trip this test and have to update the comment.
    """
    import inspect

    src = inspect.getsource(OptimizeStyleHandler)
    assert "self._style_repo" not in src
    assert "self._repo" not in src
    assert "record_event" not in src
    # The handler holds ONE collaborator (the chat model), and that's
    # the only instance attribute.
    assert OptimizeStyleHandler.__slots__ == ("_chat_model",)
