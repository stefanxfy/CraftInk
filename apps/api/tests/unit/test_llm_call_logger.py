"""Unit tests for the LLM-call audit log (``app.observability.llm_call_logger``).

Covers the contract documented in the module docstring:

  * one JSONL line per request / response / error;
  * parameters and response bodies are NOT truncated (explicit user
    requirement);
  * the :class:`RedactingFilter` is wired on the file handler so a
    stray ``api_key=...`` in a prompt is scrubbed before it hits disk;
  * ``install_llm_call_logger`` is idempotent — calling it twice does
    not stack file handlers;
  * the deterministic stand-in (``DeterministicChatModel``) and the
    connectivity probe do NOT trigger any log writes.

We use ``tmp_path`` (the pattern preferred by ``tests/unit/test_zip_safety.py``)
to inject the log destination. The repo doesn't use ``caplog`` anywhere
else; we follow the precedent set by ``tests/unit/test_sentry_init.py``
whenever we need to monkey-patch a module-level symbol.
"""
from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from app.observability import llm_call_logger as _logger_mod
from app.observability.llm_call_logger import (
    LlmCallLogger,
    install_llm_call_logger,
    serialize,
)


# =====================================================================
# Fakes + fixtures
# =====================================================================


class _FakeChatModel(BaseChatModel):
    """Stand-in chat model that returns a canned AIMessage.

    Implements ``bind_tools`` via ``self.bind`` (matching the
    ``DeterministicChatModel`` pattern in production code) so the
    callback plumbing LangChain wires around ``ainvoke`` fires the
    ``on_llm_start`` / ``on_llm_end`` hooks for real.
    """

    model_name: str = "fake-llm-logger"
    canned_tool_name: str = "DraftArticle"
    canned_args: dict = Field(default_factory=dict)

    def bind_tools(self, tools, **kwargs):  # noqa: ARG002
        return self.bind(tools=tools, **kwargs)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
        ai = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": self.canned_tool_name,
                    "id": "call-fake-1",
                    "args": self.canned_args
                    or {
                        "paragraphs": [
                            {
                                "paragraph_id": "p1",
                                "ordinal": 1,
                                "content_md": "段一。",
                            }
                        ],
                        "retrieval_queries": [],
                    },
                }
            ],
            usage_metadata={
                "input_tokens": 1,
                "output_tokens": 2,
                "total_tokens": 3,
            },
        )
        return ChatResult(generations=[ChatGeneration(message=ai)])

    @property
    def _llm_type(self) -> str:
        return "fake-llm-logger"


@pytest.fixture
def fresh_logger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Install the LLM-call logger at ``tmp_path`` and reset the singleton.

    Two non-obvious things going on here:

    1. The file is ``touch()``-ed up front so tests asserting "nothing
       was logged" can call ``read_text()`` without ``FileNotFoundError``
       — the underlying ``FileHandler`` is in append mode and only
       creates the file on first ``emit``.

    2. We **clear the global logger's handlers** before each install. The
       production ``install_llm_call_logger`` is idempotent — it skips
       re-installing if any ``FileHandler`` is already attached — which
       is correct in production (path is fixed at startup) but a footgun
       in tests: a previous test's FileHandler would be left pointing at
       its own ``tmp_path``, and subsequent tests would silently write
       there while asserting on the new path. Clearing handlers gives
       each test a clean slate without weakening the production
       contract.
    """
    log_path = tmp_path / "llm-calls.log"
    log_path.touch()
    global_logger = logging.getLogger(_logger_mod._LOGGER_NAME)
    global_logger.handlers.clear()
    _logger_mod._LLM_LOGGER = None
    install_llm_call_logger(log_path=log_path)
    LlmCallLogger.reset_singleton()
    monkeypatch.setattr(_logger_mod, "_LLM_LOGGER", _logger_mod._LLM_LOGGER)
    return log_path


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


# =====================================================================
# File sink + serialization
# =====================================================================


def test_install_is_idempotent(fresh_logger: Path) -> None:
    """Calling ``install_llm_call_logger`` twice does not stack FileHandlers.

    The repo's ``install_redacting_filter`` follows the same pattern
    (see ``app/observability/log_redaction.py``); we mirror it here.
    Uses the ``fresh_logger`` fixture so cross-test handler pollution
    from earlier tests in the file doesn't trip the assertion. We count
    FileHandlers specifically because pytest's logging plugin attaches
    its own ``LogCaptureHandler`` instances to the logger — those are
    out of scope for this assertion.
    """
    install_llm_call_logger(log_path=fresh_logger)
    n = sum(isinstance(h, logging.FileHandler) for h in _logger_mod._LLM_LOGGER.handlers)
    install_llm_call_logger(log_path=fresh_logger)
    assert (
        sum(
            isinstance(h, logging.FileHandler)
            for h in _logger_mod._LLM_LOGGER.handlers
        )
        == n
        == 1
    )


def test_logger_writes_one_jsonl_line_per_request(fresh_logger: Path) -> None:
    """``on_llm_start`` writes one JSONL line; ``json.loads`` parses cleanly."""
    cb = LlmCallLogger()
    rid = uuid.uuid4()
    cb.on_llm_start(
        serialized={"name": "ChatOpenAI", "kwargs": {"model": "gpt-4"}},
        prompts=["hello"],
        run_id=rid,
        metadata={"craftink_run_id": "run-1", "craftink_node_name": "draft"},
    )

    recs = _read_jsonl(fresh_logger)
    assert len(recs) == 1
    assert recs[0]["event"] == "request"
    assert recs[0]["prompts"] == ["hello"]
    assert recs[0]["node_name"] == "draft"
    assert recs[0]["craftink_run_id"] == "run-1"
    assert recs[0]["langchain_run_id"] == str(rid)


def test_logger_writes_one_jsonl_line_per_response(fresh_logger: Path) -> None:
    """``on_llm_end`` writes one JSONL line with full AIMessage payload."""
    cb = LlmCallLogger()
    rid = uuid.uuid4()
    cb.on_llm_start(
        serialized={"name": "ChatOpenAI"},
        prompts=["x"],
        run_id=rid,
        metadata={"craftink_run_id": "r1", "craftink_node_name": "reflect"},
    )
    response = ChatResult(
        generations=[
            ChatGeneration(
                message=AIMessage(
                    content="hi",
                    tool_calls=[
                        {"name": "CritiqueDraft", "id": "tc1", "args": {"a": 1}}
                    ],
                    usage_metadata={
                        "input_tokens": 5,
                        "output_tokens": 7,
                        "total_tokens": 12,
                    },
                )
            )
        ],
        llm_output={"id": "x", "model_name": "gpt-4"},
    )
    cb.on_llm_end(response, run_id=rid)

    recs = _read_jsonl(fresh_logger)
    assert len(recs) == 2
    req, resp = recs
    assert req["event"] == "request"
    assert resp["event"] == "response"
    assert resp["generations"][0]["tool_calls"][0]["args"] == {"a": 1}
    assert resp["generations"][0]["usage_metadata"]["total_tokens"] == 12
    assert resp["raw_llm_output_keys"] == ["id", "model_name"]


def test_logger_does_not_truncate_long_content(fresh_logger: Path) -> None:
    """A 200 KB prompt body survives intact (explicit user requirement)."""
    cb = LlmCallLogger()
    rid = uuid.uuid4()
    big = "x" * 200_000
    cb.on_llm_start(
        serialized={"name": "ChatOpenAI"},
        prompts=[big],
        run_id=rid,
    )

    raw = fresh_logger.read_text()
    assert len(raw) > 200_000
    recs = _read_jsonl(fresh_logger)
    assert recs[0]["prompts"][0] == big
    assert len(recs[0]["prompts"][0]) == 200_000


def test_logger_scrubs_api_key_via_redaction(fresh_logger: Path) -> None:
    """A stray ``api_key=sk-...`` in a prompt is replaced by the
    existing :class:`RedactingFilter` before the line reaches disk."""
    cb = LlmCallLogger()
    cb.on_llm_start(
        serialized={"name": "ChatOpenAI"},
        prompts=["login attempt api_key=sk-test-abcdef1234567890 result=ok"],
        run_id=uuid.uuid4(),
    )

    raw = fresh_logger.read_text()
    assert "sk-test-abcdef1234567890" not in raw
    assert "api_key=***" in raw


def test_logger_scrubs_secret_ref_keeps_json_valid(fresh_logger: Path) -> None:
    """Regression for the 2026-07 llm-calls.log corruption.

    langchain serialises a ``ChatOpenAI``'s ``SecretStr`` constructor
    kwarg into ``serialized["kwargs"]["openai_api_key"]`` as a
    ``{"lc": 1, "type": "secret", "id": ["OPENAI_API_KEY"]}`` env-var
    pointer (NOT a real key). The ``RedactingFilter`` regex then eats
    the JSON key's structural quotes + colon and rewrites the span to
    ``openai_api_key=***"lc...``, turning the whole JSONL line into
    unparseable garbage. ``_scrub_secrets`` deletes the key at the dict
    level before ``json.dumps``, so the line stays valid JSON while the
    real in-prompt key (handled by the filter) is still redacted.
    """
    from app.observability.llm_call_logger import _scrub_secrets

    # Mirror the EXACT shape langchain emits in on_llm_start.serialized.
    langchain_secret_ref = {
        "lc": 1,
        "type": "secret",
        "id": ["OPENAI_API_KEY"],
    }
    cb = LlmCallLogger()
    cb.on_llm_start(
        serialized={
            "name": "ChatOpenAI",
            "kwargs": {
                "model": "gpt-4o",
                "temperature": 0.7,
                "openai_api_key": langchain_secret_ref,
            },
        },
        prompts=["hello"],
        run_id=uuid.uuid4(),
    )

    # (a) The written line is still valid JSON (this is the regression).
    recs = _read_jsonl(fresh_logger)
    assert len(recs) == 1
    assert recs[0]["event"] == "request"

    # (b) The secret-bearing key is gone from model_kwargs, but the
    # benign siblings survive — scrub is surgical, not a blanket wipe.
    mk = recs[0]["model_kwargs"]
    assert "openai_api_key" not in mk
    assert mk["model"] == "gpt-4o"
    assert mk["temperature"] == 0.7

    # (c) The unit scrubber handles the langchain payload directly.
    cleaned = _scrub_secrets({"openai_api_key": langchain_secret_ref, "keep": 1})
    assert cleaned == {"keep": 1}

    # (d) Benign values that merely CONTAIN the word "secret" (e.g. a
    # langchain ``type: secret`` under a non-sensitive key) are kept —
    # scrub matches dict KEYS, not values.
    preserved = _scrub_secrets({"type": "secret", "name": "ok"})
    assert preserved == {"type": "secret", "name": "ok"}


def test_serialize_handles_arbitrary_objects() -> None:
    """``default=str`` fallback keeps Path / UUID / datetime log-safe."""
    rec = {
        "uuid": uuid.uuid4(),
        "path": Path("/tmp/x"),
        "when": "2026-07-21T09:00:00Z",
    }
    line = serialize(rec)
    # No exception == success; round-trip is best-effort because we used
    # str fallback, so we just sanity-check the keys are present.
    assert "uuid" in line and "path" in line and "when" in line


# =====================================================================
# Request / response correlation via langchain_run_id
# =====================================================================


def test_callback_correlates_request_and_response(fresh_logger: Path) -> None:
    """The same ``run_id`` ties the request and response lines; the
    business context is replayed onto the response."""
    cb = LlmCallLogger()
    rid = uuid.uuid4()
    cb.on_llm_start(
        serialized={"name": "ChatOpenAI"},
        prompts=["p"],
        run_id=rid,
        metadata={
            "craftink_run_id": "task-abc",
            "craftink_node_name": "rewrite",
            "round_index": 3,
        },
    )
    cb.on_llm_end(
        ChatResult(generations=[ChatGeneration(message=AIMessage(content=""))]),
        run_id=rid,
    )

    req, resp = _read_jsonl(fresh_logger)
    assert req["langchain_run_id"] == str(rid)
    assert resp["langchain_run_id"] == str(rid)
    # Business context propagates from start → end via the per-run stash.
    assert resp["craftink_run_id"] == "task-abc"
    assert resp["node_name"] == "rewrite"
    assert resp["round_index"] == 3


def test_orphan_end_without_start_does_not_log(fresh_logger: Path) -> None:
    """``on_llm_end`` without a matching ``on_llm_start`` is a no-op —
    prevents random upstream callbacks from polluting our file."""
    cb = LlmCallLogger()
    cb.on_llm_end(
        ChatResult(generations=[ChatGeneration(message=AIMessage(content=""))]),
        run_id=uuid.uuid4(),
    )
    assert fresh_logger.read_text() == ""


# =====================================================================
# Integration with invoke_structured (the graph actor chokepoint)
# =====================================================================


def test_invoke_structured_triggers_callback(fresh_logger: Path) -> None:
    """End-to-end: ``invoke_structured`` writes request + response with
    the business ``run_id`` / ``node_name`` from the new kwargs."""
    import asyncio

    from app.infrastructure.langgraph.nodes._actor import invoke_structured
    from app.infrastructure.langgraph.schemas import DraftArticle

    rid = uuid.uuid4()

    async def run() -> None:
        await invoke_structured(
            _FakeChatModel(),
            DraftArticle,
            [],
            tool_name="DraftArticle",
            run_id=rid,
            node_name="generate_draft",
        )

    asyncio.run(run())

    recs = _read_jsonl(fresh_logger)
    assert len(recs) == 2
    assert recs[0]["event"] == "request"
    assert recs[0]["node_name"] == "generate_draft"
    assert recs[0]["craftink_run_id"] == str(rid)
    assert recs[1]["event"] == "response"
    assert recs[1]["generations"][0]["tool_calls"][0]["name"] == "DraftArticle"


def test_deterministic_model_does_not_trigger_callback(fresh_logger: Path) -> None:
    """``DeterministicChatModel`` is the offline stand-in (not a real
    LLM call); the user explicitly opted out of logging it."""
    import asyncio

    from app.adapters.llm.deterministic import DeterministicChatModel
    from app.infrastructure.langgraph.nodes._actor import invoke_structured
    from app.infrastructure.langgraph.schemas import DraftArticle

    async def run() -> None:
        await invoke_structured(
            DeterministicChatModel(),
            DraftArticle,
            [],
            tool_name="DraftArticle",
            run_id=uuid.uuid4(),
            node_name="generate_draft",
        )

    asyncio.run(run())
    # Both request and response are skipped — no orphan line.
    assert fresh_logger.read_text() == ""


# =====================================================================
# Integration with ExtractStyle (the other LLM chokepoint)
# =====================================================================


def test_extract_style_triggers_callback(fresh_logger: Path) -> None:
    """ExtractStyleHandler invokes the chat model directly; the LangChain
    callback fires through langchain's BaseChatModel plumbing and our
    handler logs it.

    Note on the fake: production ainvoke routes through BaseChatModel,
    which fires ``on_chat_model_start`` → (BaseCallbackHandler default) →
    ``on_llm_start`` around ``_generate``. Our fake only overrides
    ``_generate`` to return a canned AIMessage; the framework does the
    rest. If ExtractStyle ever stops threading ``config`` (callbacks)
    through, the callback hook won't fire and this test will go red.
    """
    import asyncio

    from app.application.commands.extract_style import (
        ExtractStyleCommand,
        ExtractStyleHandler,
    )
    from app.observability.llm_call_logger import LlmCallLogger

    class _FakeChatModel(BaseChatModel):
        model_name: str = "fake-extract-logger"

        def bind(self, **kwargs):  # noqa: ARG002
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ARG002
            # Plain AIMessage — the handler reads ``content`` directly (no
            # structured-output wrapping). langchain's BaseChatModel fires
            # ``on_chat_model_start`` → (BaseCallbackHandler default) →
            # ``on_llm_start`` around ``_generate``, so ``LlmCallLogger``
            # records the call without us triggering the callback by hand.
            return ChatResult(
                generations=[
                    ChatGeneration(message=AIMessage(content="## 文风DNA\n- 沉稳克制"))
                ]
            )

        @property
        def _llm_type(self) -> str:
            return "fake-extract-logger"

    handler = ExtractStyleHandler(_FakeChatModel())
    cmd = ExtractStyleCommand(
        name="test-style",
        reference_texts=["示例参考文本"],
        user_hint=None,
        max_tokens=1024,
        enable_thinking=None,
        preset_key=None,
    )

    async def run() -> None:
        await handler.handle(cmd)

    asyncio.run(run())

    recs = _read_jsonl(fresh_logger)
    # ExtractStyle goes through a chain (``bind().with_structured_output().ainvoke``)
    # so both the chain-level ``on_llm_start`` AND the structured-output inner
    # call may fire. We assert the BUSINESS record (node_name=extract_style)
    # exists at least once.
    assert any(
        r["event"] in {"request", "response"} and r["node_name"] == "extract_style"
        for r in recs
    ), recs


# =====================================================================
# Connectivity probe does NOT log
# =====================================================================


def test_connectivity_probe_does_not_trigger_callback(fresh_logger: Path) -> None:
    """The admin ``POST /v1/llm-providers/{id}/test`` probe goes through
    ``ConnectivityTester.ping.ainvoke`` WITHOUT passing ``config`` —
    so no callback is attached, and no log line is written."""
    import asyncio

    from langchain_core.messages import HumanMessage

    # We don't need a real connectivity setup; we just need to confirm that
    # an ``ainvoke`` call without ``config`` does not produce a log line.
    model = _FakeChatModel()

    async def ping() -> Any:
        # Mirror ConnectivityTester.test_config's bind + ainvoke pattern.
        return await model.bind(max_tokens=4).ainvoke([HumanMessage(content="ping")])

    asyncio.run(ping())
    assert fresh_logger.read_text() == ""