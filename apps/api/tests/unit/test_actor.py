"""Unit tests for ``nodes._actor.invoke_structured`` (US5 refactor — Step 17b).

Pins the actor helper's core contract:
  * bind_tools + forced tool_choice + PydanticToolsParser → returns the
    parsed schema + the raw AIMessage;
  * the AIMessage is returned so the caller appends it to the messages
    channel (tool_call + tool_call_id intact for ToolNode dispatch);
  * on a schema/parse failure, the helper retries up to ``max_retries``,
    feeding the pydantic error detail back as a ToolMessage so the model
    knows WHICH field was wrong (ResponderWithRetries pattern);
  * provider reasoning is NORMALIZED, not forwarded: the adapter relocates
    MiniMax ``<think>…</think>`` out of content into
    ``additional_kwargs["reasoning_content"]`` (GLM already sits there), so
    content stays clean and langchain's whitelist serializer never re-feeds
    it. FR-013/FR-025 compliance is structural: raw CoT never enters the
    messages channel, so it can never reach the reviewer UI.
"""
from __future__ import annotations

from typing import Any

import pytest

from app.adapters.llm.reasoning import get_adapter
from app.infrastructure.langgraph.nodes._actor import invoke_structured
from app.infrastructure.langgraph.schemas import DraftArticle

from langchain_core.messages import AIMessage, ToolMessage


def _fake_draft_chat_model(
    *,
    fail_first_n: int = 0,
    reasoning_text: str | None = None,
    think_in_content: str | None = None,
) -> Any:
    """Stand-in chat model:
      - first ``fail_first_n`` calls return a malformed DraftArticle tool-call
        (wrong type for ``paragraphs``) so the retry path is exercised;
      - subsequent calls return a well-formed tool-call;
      - ``reasoning_text`` → ``additional_kwargs["reasoning_content"]`` (GLM
        form: reasoning already on the canonical key, clean content);
      - ``think_in_content`` → embedded in content as ``<think>…</think>``
        (MiniMax form) on both fail and good returns, so the normalize step
        and the retry re-send path can both be exercised;
      - every received message list is recorded on the model as ``received``
        so a test can assert what a retry attempt actually saw.
    """
    calls = {"n": 0}
    received: list[list] = []

    def _content() -> str:
        return f"<think>{think_in_content}</think>" if think_in_content else ""

    class _Model:
        def bind_tools(self, tools, **kwargs):
            return self  # ignore tool binding for the test

        async def ainvoke(self, messages, **kwargs):
            calls["n"] += 1
            received.append(list(messages))
            extra = {"reasoning_content": reasoning_text} if reasoning_text else {}
            if calls["n"] <= fail_first_n:
                return AIMessage(
                    content=_content(),
                    tool_calls=[{
                        "name": "DraftArticle",
                        "args": {"paragraphs": "not-a-list"},  # malformed
                        "id": f"call-bad-{calls['n']}",
                    }],
                    additional_kwargs=extra,
                )
            return AIMessage(
                content=_content(),
                tool_calls=[{
                    "name": "DraftArticle",
                    "args": {
                        "paragraphs": [
                            {"paragraph_id": "p1", "ordinal": 1,
                             "content_md": "段一。"},
                        ],
                        "retrieval_queries": [],
                    },
                    "id": f"call-good-{calls['n']}",
                }],
                additional_kwargs=extra,
            )

    model = _Model()
    model.received = received  # type: ignore[attr-defined]
    return model


# ------------------------------------------------------------------
# usage_from — prompt-cache extraction (drives the stage UI's 缓存率)
# ------------------------------------------------------------------


def test_usage_from_extracts_cache_read_from_input_token_details() -> None:
    """langchain maps openai ``prompt_tokens_details.cached_tokens`` onto
    ``input_token_details.cache_read``; usage_from must surface it so the
    stage timeline can render 缓存率 = cached / prompt."""
    from app.infrastructure.langgraph.nodes._actor import usage_from

    ai = AIMessage(
        content="",
        usage_metadata={
            "input_tokens": 1000,
            "output_tokens": 200,
            "total_tokens": 1200,
            "input_token_details": {"cache_read": 600},
        },
    )
    usage = usage_from(ai)
    assert usage is not None
    assert usage["prompt_tokens"] == 1000
    assert usage["completion_tokens"] == 200
    assert usage["total_tokens"] == 1200
    assert usage["cached_tokens"] == 600


def test_usage_defaults_cached_to_zero_without_token_details() -> None:
    """Providers that don't report prompt caching (no input_token_details)
    yield cached_tokens=0 — the UI then shows 缓存率 '—'. Never None /
    never raises."""
    from app.infrastructure.langgraph.nodes._actor import usage_from

    ai = AIMessage(
        content="",
        usage_metadata={"input_tokens": 50, "output_tokens": 10, "total_tokens": 60},
    )
    usage = usage_from(ai)
    assert usage is not None
    assert usage["cached_tokens"] == 0


# ------------------------------------------------------------------
# Happy path
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invoke_structured_returns_parsed_and_ai_message() -> None:
    model = _fake_draft_chat_model()
    parsed, ai = await invoke_structured(
        model, DraftArticle, [], tool_name="DraftArticle"
    )
    assert isinstance(parsed, DraftArticle)
    assert parsed.paragraphs[0].paragraph_id == "p1"
    assert isinstance(ai, AIMessage)
    assert ai.tool_calls[0]["name"] == "DraftArticle"
    # tool_call_id intact so the ToolNode can dispatch the retrieval_queries.
    assert ai.tool_calls[0]["id"].startswith("call-good-")


# ------------------------------------------------------------------
# Retry path — feeds pydantic error detail back
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invoke_structured_retries_on_malformed_then_succeeds() -> None:
    """A malformed first call must trigger a retry that feeds the parse
    error back as a ToolMessage; the second (well-formed) call succeeds."""
    model = _fake_draft_chat_model(fail_first_n=1)
    parsed, ai = await invoke_structured(
        model, DraftArticle, [], tool_name="DraftArticle", max_retries=3
    )
    assert isinstance(parsed, DraftArticle)
    # The successful call is the 2nd attempt.
    assert ai.tool_calls[0]["id"] == "call-good-2"


@pytest.mark.asyncio
async def test_invoke_structured_raises_after_exhausting_retries() -> None:
    """Every attempt malformed → ValidationError (the node surfaces this so
    the graph fails the task with a clear code instead of looping)."""
    from app.domain.shared.errors import ValidationError

    model = _fake_draft_chat_model(fail_first_n=99)  # always malformed
    with pytest.raises(ValidationError):
        await invoke_structured(
            model, DraftArticle, [], tool_name="DraftArticle", max_retries=2
        )


# ------------------------------------------------------------------
# Thinking is NOT forwarded (FR-013 / FR-025 structural compliance)
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invoke_structured_preserves_canonical_reasoning() -> None:
    """Reasoning is normalized, not dropped. The GLM form already lives on
    the canonical ``additional_kwargs["reasoning_content"]`` key with clean
    content, so the adapter's ThinkTagExtractor is a legitimate no-op and
    the key is preserved verbatim. The helper returns this single AIMessage
    — no HumanMessage wrapping the thinking is ever synthesized, so nothing
    derived from reasoning reaches the messages channel."""
    model = _fake_draft_chat_model(reasoning_text="let me think about this article...")
    parsed, ai = await invoke_structured(
        model, DraftArticle, [], tool_name="DraftArticle",
        adapter=get_adapter("GLM"),
    )
    # GLM form is already canonical → key preserved untouched, content clean.
    assert ai.additional_kwargs.get("reasoning_content") == "let me think about this article..."
    assert "<think>" not in (ai.content or "")
    assert isinstance(ai, AIMessage)


@pytest.mark.asyncio
async def test_invoke_structured_extracts_minimax_think_from_content() -> None:
    """MiniMax embeds reasoning in content as ``<think>…</think>``. The
    adapter must relocate it to ``additional_kwargs["reasoning_content"]``
    and clean content so it is never re-fed to the LLM — regression for the
    leak observed in var/log/llm-http.log (prior-turn assistant content
    accumulating ``<think>`` across reflection rounds)."""
    model = _fake_draft_chat_model(think_in_content="plan the article structure")
    parsed, ai = await invoke_structured(
        model, DraftArticle, [], tool_name="DraftArticle",
        adapter=get_adapter("MINIMAX"),
    )
    assert isinstance(parsed, DraftArticle)
    assert "<think>" not in ai.content
    assert ai.content == ""
    assert ai.additional_kwargs["reasoning_content"] == "plan the article structure"


@pytest.mark.asyncio
async def test_invoke_structured_retry_resends_corrective_human_not_malformed_ai() -> None:
    """On a parse failure, the next attempt MUST NOT re-feed the prior
    malformed ``AIMessage`` (that would let the model keep editing its own
    broken JSON — see 2026-07-22 18:01:47 ``DraftArticle`` ``content_md``
    dict-vs-str failure in ``llm-http.log``). Instead the helper re-derives
    the conversation from the original ``messages`` and appends a single
    corrective ``HumanMessage`` listing the field-path issues. The failed
    ``AIMessage`` and any prior ``ToolMessage`` are NOT re-fed.
    """
    model = _fake_draft_chat_model(fail_first_n=1, think_in_content="leaked thought")
    parsed, ai = await invoke_structured(
        model, DraftArticle, [], tool_name="DraftArticle", max_retries=3,
        adapter=get_adapter("MINIMAX"),
    )
    assert isinstance(parsed, DraftArticle)
    # Two calls: 1st malformed (retried), 2nd success.
    assert len(model.received) == 2
    # The 2nd attempt's conversation must contain a corrective HumanMessage
    # (with the schema failure description) — not the prior AIMessage and
    # not a synthetic ToolMessage. This is the "no anchoring" contract.
    second_attempt = model.received[1]
    assert not any(isinstance(m, ToolMessage) for m in second_attempt), (
        "failed ToolMessage must not be re-fed on retry"
    )
    # The prior malformed AIMessage must NOT be in the second attempt.
    from_attempt_1 = [m for m in second_attempt if isinstance(m, AIMessage)]
    assert from_attempt_1 == [], (
        "failed AIMessage must not be re-fed on retry (would cause anchoring)"
    )
    # There must be a corrective HumanMessage at the tail.
    last = second_attempt[-1]
    from langchain_core.messages import HumanMessage
    assert isinstance(last, HumanMessage)
    assert "DraftArticle" in last.content
    assert "content_md" in last.content or "paragraphs" in last.content
    # Returned ai is the SUCCESS one (2nd attempt), with normalized content.
    assert "<think>" not in (ai.content or "")
    assert ai.additional_kwargs.get("reasoning_content") == "leaked thought"


# ------------------------------------------------------------------
# Field-path-specific retry feedback (regression for 2026-07-22 18:01:47)
# ------------------------------------------------------------------


def _content_md_dict_model() -> Any:
    """Mock model that reproduces the production failure shape: LLM emits
    ``paragraphs[4].content_md`` and ``paragraphs[6].content_md`` as JSON
    objects instead of strings. Used by the field-path retry tests.
    """
    received: list[list] = []

    class _Model:
        def bind_tools(self, tools, **kwargs):
            return self

        async def ainvoke(self, messages, **kwargs):
            received.append(list(messages))
            call_n = len(received)
            if call_n == 1:
                # Reproduce 2026-07-22 18:01:47 — content_md as dict.
                return AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "DraftArticle",
                        "args": {
                            "paragraphs": [
                                {"paragraph_id": "p5", "ordinal": 5,
                                 "content_md": {"NO_REVISIONS_NEEDED": "x"}},
                                {"paragraph_id": "p7", "ordinal": 7,
                                 "content_md": {"NO_REVISIONS_NEEDED": "y"}},
                            ],
                            "retrieval_queries": [],
                        },
                        "id": "call-bad-1",
                    }],
                )
            # Second attempt: well-formed.
            return AIMessage(
                content="",
                tool_calls=[{
                    "name": "DraftArticle",
                    "args": {
                        "paragraphs": [
                            {"paragraph_id": "p5", "ordinal": 5,
                             "content_md": "正确的字符串。"},
                        ],
                        "retrieval_queries": [],
                    },
                    "id": "call-good-2",
                }],
            )

    model = _Model()
    model.received = received  # type: ignore[attr-defined]
    return model


@pytest.mark.asyncio
async def test_invoke_structured_corrective_message_lists_field_paths() -> None:
    """The corrective HumanMessage on retry must include the dotted path of
    each failing field (e.g. ``paragraphs[0].content_md``), not just a
    generic 'something failed' string. This is what the model needs to
    correct the actual fields, and is the load-bearing change that
    addresses the 2026-07-22 18:01:47 ``content_md``-as-dict failure.

    Note: pydantic v2's ``loc`` for a list-typed field is the 0-based
    index into the list (``("paragraphs", 0, "content_md")``), NOT the
    paragraph ``ordinal``. We assert on indices since that is what the
    model actually receives in the corrective message.
    """
    model = _content_md_dict_model()
    await invoke_structured(
        model, DraftArticle, [], tool_name="DraftArticle", max_retries=3,
    )
    assert len(model.received) == 2
    last = model.received[1][-1]
    from langchain_core.messages import HumanMessage
    assert isinstance(last, HumanMessage)
    # Both failing field paths must appear in the corrective message.
    # Pydantic loc is the list index, so paragraphs[0] and paragraphs[1].
    assert "paragraphs[0].content_md" in last.content
    assert "paragraphs[1].content_md" in last.content
    # And the explicit content_md-is-Markdown-string hint must be present
    # for DraftArticle / RewriteArticle tool calls.
    assert "Markdown 字符串" in last.content


@pytest.mark.asyncio
async def test_invoke_structured_corrective_message_caps_at_five_issues() -> None:
    """When more than ``_MAX_RETRY_ISSUES`` (=5) fields fail, the
    corrective message must list at most 5 issues. Past that the model
    would drown in a wall of text and lose focus.
    """
    received: list[list] = []

    class _Model:
        def bind_tools(self, tools, **kwargs):
            return self

        async def ainvoke(self, messages, **kwargs):
            received.append(list(messages))
            if len(received) == 1:
                # 8 paragraphs with content_md as dict — 8 validation issues.
                return AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "DraftArticle",
                        "args": {
                            "paragraphs": [
                                {"paragraph_id": f"p{i}", "ordinal": i,
                                 "content_md": {"bad": "obj"}}
                                for i in range(1, 9)
                            ],
                            "retrieval_queries": [],
                        },
                        "id": "call-bad-1",
                    }],
                )
            return AIMessage(
                content="",
                tool_calls=[{
                    "name": "DraftArticle",
                    "args": {
                        "paragraphs": [
                            {"paragraph_id": "p1", "ordinal": 1,
                             "content_md": "ok"},
                        ],
                        "retrieval_queries": [],
                    },
                    "id": "call-good-2",
                }],
            )

    model = _Model()
    model.received = received  # type: ignore[attr-defined]
    await invoke_structured(
        model, DraftArticle, [], tool_name="DraftArticle", max_retries=3,
    )
    last = received[1][-1]
    # Count "Field '" occurrences — must be ≤ 5.
    issue_count = last.content.count("Field '")
    assert issue_count <= 5
    assert issue_count >= 1


@pytest.mark.asyncio
async def test_invoke_structured_exhaustion_raises_with_notes() -> None:
    """When ``max_retries`` is exhausted, the final ``ValidationError``
    must carry the field-path issues via ``__notes__`` so logging /
    Sentry can surface them without re-parsing. Regression for the
    2026-07-22 18:01:47 failure that gave operators no way to see which
    fields were wrong from the log alone.
    """
    from app.domain.shared.errors import ValidationError

    model = _content_md_dict_model()
    # Force every attempt to fail by monkey-patching the second ainvoke
    # to also return a malformed payload. Simpler: just call with
    # ``max_retries=1`` so we exhaust immediately after the first failure.
    with pytest.raises(ValidationError) as exc_info:
        await invoke_structured(
            model, DraftArticle, [], tool_name="DraftArticle", max_retries=1,
        )
    # The final error must carry the field-path issues on ``__notes__``.
    notes = getattr(exc_info.value, "__notes__", None)
    assert notes, "ValidationError must carry field-path issues on __notes__"
    joined = "\n".join(notes)
    # pydantic v2 reports the LIST INDEX, not the paragraph ordinal.
    assert "paragraphs[0].content_md" in joined
    # And the standard details must still be intact (existing contract).
    assert exc_info.value.details.get("tool") == "DraftArticle"
    assert exc_info.value.details.get("last_error")


@pytest.mark.asyncio
async def test_invoke_structured_does_not_refeed_malformed_ai_on_retry() -> None:
    """Tightest version of the no-anchoring contract: across the entire
    retry loop, NO ``AIMessage`` produced by a previous attempt may
    appear in a later attempt's conversation. This prevents the model
    from editing its own broken JSON.
    """
    received: list[list] = []

    class _Model:
        def bind_tools(self, tools, **kwargs):
            return self

        async def ainvoke(self, messages, **kwargs):
            received.append(list(messages))
            n = len(received)
            # Always malformed until the 3rd attempt.
            if n < 3:
                return AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "DraftArticle",
                        "args": {"paragraphs": "not-a-list"},  # always wrong
                        "id": f"call-bad-{n}",
                    }],
                )
            return AIMessage(
                content="",
                tool_calls=[{
                    "name": "DraftArticle",
                    "args": {
                        "paragraphs": [
                            {"paragraph_id": "p1", "ordinal": 1,
                             "content_md": "ok"},
                        ],
                        "retrieval_queries": [],
                    },
                    "id": "call-good-3",
                }],
            )

    model = _Model()
    model.received = received  # type: ignore[attr-defined]
    await invoke_structured(
        model, DraftArticle, [], tool_name="DraftArticle", max_retries=3,
    )
    assert len(model.received) == 3
    # The 2nd and 3rd attempts must contain NO AIMessage from prior attempts.
    for attempt_idx in (1, 2):
        prior_ai_in_attempt = [
            m for m in model.received[attempt_idx] if isinstance(m, AIMessage)
        ]
        assert prior_ai_in_attempt == [], (
            f"attempt {attempt_idx + 1} re-fed a prior AIMessage: {prior_ai_in_attempt}"
        )