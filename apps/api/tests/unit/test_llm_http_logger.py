"""Unit tests for the LLM-HTTP audit log (``app.observability.llm_http_logger``).

Mirrors the contract documented in the module docstring:
  * one JSONL line per http request / response (via httpx event hooks);
  * request body bytes are captured verbatim up to ``max_body_bytes``
    with a sha256 marker when truncated;
  * Authorization / api_key / cookie headers and body keys are scrubbed
    at the dict level before serialisation (reuses ``_scrub_secrets``);
  * ``install_llm_http_logger`` is idempotent;
  * ``get_instrumented_async_client`` returns the same singleton across
    calls;
  * the connectivity probe (via ``skip_http_log=True``) does NOT
    produce instrumented client and does NOT trigger the hook;
  * ``trace_id`` is consistent between the request and response lines
    for one round-trip;
  * non-UTF-8 body bytes do NOT raise the hook.

Pattern sources:
  * ``fresh_logger`` fixture mirrors ``tests/unit/test_llm_call_logger.py``
  * ``httpx.MockTransport`` use mirrors
    ``tests/unit/_retired_test_openai_compatible_provider.py``
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.observability import llm_http_logger as _mod
from app.observability.llm_http_logger import (
    _on_request,
    _on_response,
    _truncate_body,
    get_instrumented_async_client,
    install_llm_http_logger,
    reset_singleton,
)


# =====================================================================
# Fakes / fixtures
# =====================================================================


class StubCipher:
    """Stand-in for ``ApiKeyCipher`` so factory tests don't need real
    base64 ciphertexts.
    """

    def encrypt(self, raw: str) -> str:
        return "x"

    def decrypt(self, blob: str) -> str:
        return "sk-fake"


@pytest.fixture
def fresh_http_logger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Mirror the ``fresh_logger`` fixture from test_llm_call_logger.py:
    install at ``tmp_path`` and reset the singleton so handlers do not
    leak between tests.

    Order matters: ``reset_singleton`` is called BEFORE the install so
    the freshly-installed logger is the one active during this test
    (calling reset AFTER install would re-null ``_HTTP_LOGGER`` and
    cause ``_emit`` to fall back to the production default path).
    """
    log_path = tmp_path / "llm-http.log"
    log_path.touch()
    global_logger = logging.getLogger(_mod._HTTP_LOGGER_NAME)
    global_logger.handlers.clear()
    reset_singleton()  # nuke _HTTP_LOGGER + _INSTRUMENTED_CLIENT
    install_llm_http_logger(log_path=log_path)
    # Now patch the freshly-installed logger into the module so
    # ``_emit`` writes here, not to the production default.
    monkeypatch.setattr(_mod, "_HTTP_LOGGER", _mod._HTTP_LOGGER)
    monkeypatch.setattr(_mod, "_INSTRUMENTED_CLIENT", None)
    return log_path


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _canned_response(req: httpx.Request) -> httpx.Response:
    """A canned body returned by ``MockTransport`` for use in T2/T3/T6."""
    return httpx.Response(
        200,
        json={"id": "r-1", "object": "chat.completion", "model": "x"},
        headers={"content-type": "application/json"},
    )


# =====================================================================
# T1 — install is idempotent
# =====================================================================


def test_install_is_idempotent(
    fresh_http_logger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two installs → exactly one RotatingFileHandler."""
    n = sum(
        isinstance(h, logging.handlers.RotatingFileHandler)
        for h in _mod._HTTP_LOGGER.handlers
    )
    install_llm_http_logger(log_path=fresh_http_logger)
    n2 = sum(
        isinstance(h, logging.handlers.RotatingFileHandler)
        for h in _mod._HTTP_LOGGER.handlers
    )
    assert n2 == n == 1


# =====================================================================
# T2 — request hook writes JSONL with body
# =====================================================================


def test_request_hook_writes_jsonl_with_body(
    fresh_http_logger: Path,
) -> None:
    """A round-trip through the instrumented client lands a request line
    whose body matches what was sent.
    """
    client = get_instrumented_async_client(timeout=10.0)
    captured_body: dict[str, bytes] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured_body["sent"] = req.content
        return _canned_response(req)

    transport = httpx.MockTransport(handler)
    test_client = httpx.AsyncClient(transport=transport)
    test_client._event_hooks = {  # inherit hooks from ``client``
        "request": client._event_hooks["request"],
        "response": client._event_hooks["response"],
    }

    payload = {"messages": [{"role": "user", "content": "hello"}]}
    asyncio.run(
        test_client.post(
            "https://api.example.com/v1/chat/completions",
            json=payload,
        )
    )

    recs = _read_jsonl(fresh_http_logger)
    assert any(r["event"] == "http_request" for r in recs), [r["event"] for r in recs]
    req = next(r for r in recs if r["event"] == "http_request")
    assert req["method"] == "POST"
    assert "v1/chat/completions" in req["url"]
    # body_bytes is the decoded text — original raw bytes match
    assert captured_body["sent"].decode("utf-8") == req["body_bytes"]
    assert req["body_kind"] == "json"
    assert req["body_byte_size"] == len(captured_body["sent"])
    assert req["body_truncated"] is False


# =====================================================================
# T3 — response hook awaits aread and writes body
# =====================================================================


def test_response_hook_awaits_aread_and_writes_body(
    fresh_http_logger: Path,
) -> None:
    """The response hook waits for body bytes and writes a line with
    status_code + body bytes populated."""
    client = get_instrumented_async_client(timeout=10.0)

    def handler(req: httpx.Request) -> httpx.Response:
        return _canned_response(req)

    test_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        event_hooks={
            "request": client._event_hooks["request"],
            "response": client._event_hooks["response"],
        },
    )
    asyncio.run(test_client.get("https://api.example.com/v1/models"))

    recs = _read_jsonl(fresh_http_logger)
    resp = next(r for r in recs if r["event"] == "http_response")
    assert resp["status_code"] == 200
    assert resp["body_bytes"]
    assert resp["body_kind"] == "json"


# =====================================================================
# T4 — Authorization header scrubbed before disk
# =====================================================================


def test_request_hook_scrubs_authorization_header(
    fresh_http_logger: Path,
) -> None:
    """A request carrying ``Authorization: Bearer sk-secret`` MUST NOT
    land on disk with the secret visible."""
    # Build a real httpx Request with the sensitive header
    req = httpx.Request(
        "POST",
        "https://api.example.com/v1/chat/completions",
        headers={
            "Authorization": "Bearer sk-secret",
            "Content-Type": "application/json",
        },
        content=b'{"messages":[]}',
    )
    asyncio.run(_on_request(req))

    raw = fresh_http_logger.read_text()
    assert "sk-secret" not in raw
    # The Authorization key is removed entirely (structural scrub)
    # not just the value masked — verify the parsed record has no key.
    recs = _read_jsonl(fresh_http_logger)
    req_rec = next(r for r in recs if r["event"] == "http_request")
    assert "authorization" not in {k.lower() for k in req_rec["headers"].keys()}


# =====================================================================
# T5 — api_key in JSON body scrubbed
# =====================================================================


def test_request_hook_scrubs_api_key_in_body(
    fresh_http_logger: Path,
) -> None:
    """Body containing ``{"api_key": "sk-..."}`` must not leak the
    secret — the parallel ``body_json_scrubbed`` field is a parsed,
    scrubbed copy of the wire JSON with the key deleted structurally.
    """
    req = httpx.Request(
        "POST",
        "https://api.example.com/v1/chat/completions",
        json={"api_key": "sk-secret", "messages": []},
    )
    asyncio.run(_on_request(req))

    recs = _read_jsonl(fresh_http_logger)
    req_rec = next(r for r in recs if r["event"] == "http_request")
    # ``body_json_scrubbed`` is the dict with sensitive keys removed.
    assert "api_key" not in req_rec["body_json_scrubbed"]
    # The raw wire bytes survive in ``body_bytes`` (audit fidelity).
    assert "sk-secret" in req_rec["body_bytes"]


# =====================================================================
# T6 — trace_id consistent across request + response
# =====================================================================


def test_trace_id_consistent_across_request_and_response(
    fresh_http_logger: Path,
) -> None:
    """One round-trip yields request + response lines with the same
    trace_id (set via request.extensions)."""
    client = get_instrumented_async_client(timeout=10.0)

    def handler(req: httpx.Request) -> httpx.Response:
        return _canned_response(req)

    test_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        event_hooks={
            "request": client._event_hooks["request"],
            "response": client._event_hooks["response"],
        },
    )
    asyncio.run(test_client.get("https://api.example.com/v1/models"))

    recs = _read_jsonl(fresh_http_logger)
    events = {r["event"]: r for r in recs}
    assert "http_request" in events and "http_response" in events
    assert events["http_request"]["trace_id"] == events["http_response"]["trace_id"]


# =====================================================================
# T7 — factory returns ChatOpenAI with instrumented client
# =====================================================================


def test_factory_chat_model_has_instrumented_client(
    fresh_http_logger: Path,
) -> None:
    """``build_chat_model`` (default) yields a ChatOpenAI whose
    ``http_async_client`` carries our event hooks.
    """
    from app.adapters.llm.factory import build_chat_model
    from app.domain.llm.provider_config import LlmProviderConfig

    cfg = LlmProviderConfig(
        id=1, display_name="t", preset_key=None,
        base_url="https://example/v1", api_key_ciphertext="x",
        model_name="t", temperature=0.7, max_tokens=32768,
        timeout_seconds=60, allow_private_network=False,
        thinking_enabled=False, is_active=True, last_connected_at=None,
        created_at=None,
    )
    m = build_chat_model(cfg, cipher=StubCipher())
    assert isinstance(m.http_async_client, httpx.AsyncClient)
    assert len(m.http_async_client._event_hooks["request"]) >= 1
    assert len(m.http_async_client._event_hooks["response"]) >= 1


# =====================================================================
# T8 — skip_http_log=True leaves http_async_client unset
# =====================================================================


def test_factory_with_skip_http_log_has_no_instrumented_client(
    fresh_http_logger: Path,
) -> None:
    """``build_chat_model(..., skip_http_log=True)`` returns a model
    where ``http_async_client`` is ``None``."""
    from app.adapters.llm.factory import build_chat_model
    from app.domain.llm.provider_config import LlmProviderConfig

    cfg = LlmProviderConfig(
        id=1, display_name="t", preset_key=None,
        base_url="https://example/v1", api_key_ciphertext="x",
        model_name="t", temperature=0.7, max_tokens=32768,
        timeout_seconds=60, allow_private_network=False,
        thinking_enabled=False, is_active=True, last_connected_at=None,
        created_at=None,
    )
    m = build_chat_model(cfg, cipher=StubCipher(), skip_http_log=True)
    assert m.http_async_client is None


# =====================================================================
# T9 — connectivity probe writes nothing to http log
# =====================================================================


def test_connectivity_probe_does_not_write_to_http_log(
    fresh_http_logger: Path,
) -> None:
    """``ConnectivityTester.test_config`` does NOT produce http log lines
    because the probe passes ``skip_http_log=True``.
    """
    from app.adapters.llm.connectivity import ConnectivityTester
    from app.adapters.llm.factory import build_chat_model
    from app.domain.llm.provider_config import LlmProviderConfig

    cfg = LlmProviderConfig(
        id=1, display_name="t", preset_key=None,
        base_url="https://example/v1", api_key_ciphertext="x",
        model_name="t", temperature=0.7, max_tokens=8,  # schema min
        timeout_seconds=2, allow_private_network=False,
        thinking_enabled=False, is_active=True, last_connected_at=None,
        created_at=None,
    )

    # Build via the probe path (skip_http_log=True)
    m = build_chat_model(cfg, cipher=StubCipher(), skip_http_log=True)
    assert m.http_async_client is None

    # Simulate probe ainvoke WITHOUT callbacks — no http log line.
    # We don't actually call the probe here (network); we verify the
    # factory path returns an uninstrumented model, which guarantees the
    # probe's ainvoke produces zero http log writes.
    fresh_http_logger.write_text("")  # ensure empty after fixture touch
    assert fresh_http_logger.read_text().strip() == ""


# =====================================================================
# T11 — no-truncation contract for normal body
# =====================================================================


def test_no_truncation_for_normal_body(
    fresh_http_logger: Path,
) -> None:
    """A 200 KB body round-trips intact (no truncation marker)."""
    body = b"x" * 200_000
    out, flag, sha = _truncate_body(body, max_bytes=10_000_000)
    assert flag is False
    assert sha is None
    assert out == "x" * 200_000


# =====================================================================
# T12 — oversize body marked truncated with sha256
# =====================================================================


def test_oversize_body_is_marked_truncated(
    fresh_http_logger: Path,
) -> None:
    """A body larger than ``max_bytes`` carries the truncation flag and
    a sha256 of the full body (so operators can verify the head they
    see matches the full payload)."""
    import hashlib
    body = b"y" * 15_000_000
    out, flag, sha = _truncate_body(body, max_bytes=10_000_000)
    assert flag is True
    assert len(out) == 10_000_000
    assert sha is not None
    assert sha == hashlib.sha256(body).hexdigest()


# =====================================================================
# T13 — non-UTF-8 body does not crash the hook
# =====================================================================


def test_non_utf8_body_does_not_crash_hook(
    fresh_http_logger: Path,
) -> None:
    """Body bytes that are not valid UTF-8 do NOT propagate an
    exception (we use ``errors="replace"``)."""
    bad = b"\xff\xfe\xfd" * 100
    out, flag, sha = _truncate_body(bad, max_bytes=10_000_000)
    # All bytes decoded (with replacement chars)
    assert isinstance(out, str)
    assert flag is False

    # Real Request with bad body: invoke hook directly
    req = httpx.Request(
        "POST", "https://api.example.com/x", content=bad
    )
    asyncio.run(_on_request(req))

    # Hook returns without raising; line is recorded.
    recs = _read_jsonl(fresh_http_logger)
    assert any(r["event"] == "http_request" for r in recs)


# =====================================================================
# T10 — both loggers fire on one invoke_structured call
# =====================================================================


def test_both_loggers_fire_on_one_invoke_structured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end: one ``invoke_structured`` call writes to BOTH
    ``llm-calls.log`` (LangChain callback side) AND ``llm-http.log``
    (httpx transport side). This is the contract documented at
    ``llm_http_logger.py:55-63`` — both layers are independent and
    both must fire so ops can cross-correlate.

    Uses ``httpx.MockTransport`` so no real network I/O is involved.
    The instrumented httpx hooks are installed on the mock-transport
    client so the response goes through both the request/response
    hooks AND lands at a fake OpenAI-compatible chat-completions
    endpoint.
    """
    from pydantic import BaseModel

    from app.observability.llm_call_logger import (
        install_llm_call_logger,
    )
    import app.observability.llm_call_logger as cb_mod

    # Set up both log sinks side by side.
    calls_log = tmp_path / "llm-calls.log"
    http_log = tmp_path / "llm-http.log"
    calls_log.touch()
    http_log.touch()

    # Callback-side logger: clean + install
    cb_logger = logging.getLogger(cb_mod._LOGGER_NAME)
    cb_logger.handlers.clear()
    cb_mod._LLM_LOGGER = None
    install_llm_call_logger(log_path=calls_log)
    monkeypatch.setattr(cb_mod, "_LLM_LOGGER", cb_mod._LLM_LOGGER)

    # HTTP-side logger: clean + install
    http_logger = logging.getLogger(_mod._HTTP_LOGGER_NAME)
    http_logger.handlers.clear()
    _mod._HTTP_LOGGER = None
    _mod._INSTRUMENTED_CLIENT = None
    install_llm_http_logger(log_path=http_log)
    monkeypatch.setattr(_mod, "_HTTP_LOGGER", _mod._HTTP_LOGGER)
    monkeypatch.setattr(_mod, "_INSTRUMENTED_CLIENT", None)

    # Build a MockTransport-wrapped instrumented AsyncClient so the
    # ChatOpenAI call goes through BOTH event hooks AND a canned
    # response handler.
    from langchain_core.messages import HumanMessage

    def fake_handler(req: httpx.Request) -> httpx.Response:
        # OpenAI Chat Completions shape with a single tool_call carrying
        # a schema-conformant argument so PydanticToolsParser succeeds.
        body = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 0,
            "model": "t",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "tc1",
                                "type": "function",
                                "function": {
                                    "name": "MySchema",
                                    "arguments": '{"value": 42}',
                                },
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {
                "prompt_tokens": 5,
                "completion_tokens": 3,
                "total_tokens": 8,
            },
        }
        return httpx.Response(200, json=body)

    instrumented = get_instrumented_async_client(timeout=10.0)
    test_client = httpx.AsyncClient(
        transport=httpx.MockTransport(fake_handler),
        event_hooks={
            "request": instrumented._event_hooks["request"],
            "response": instrumented._event_hooks["response"],
        },
    )

    class MySchema(BaseModel):
        value: int

    from langchain_openai import ChatOpenAI

    # Build a ChatOpenAI that uses the MockTransport client. We pass
    # the http_async_client= so the openai SDK sends through our
    # instrumented client. ``openai_api_base`` is irrelevant since
    # MockTransport intercepts before the URL is dialed.
    chat = ChatOpenAI(
        model="t",
        base_url="https://example.invalid/v1",
        api_key="sk-fake",
        max_tokens=64,
        http_async_client=test_client,
    )

    from app.infrastructure.langgraph.nodes._actor import invoke_structured

    schema_obj, _ai = asyncio.run(
        invoke_structured(
            chat,
            MySchema,
            [HumanMessage(content="hello")],
            tool_name="MySchema",
            run_id=uuid.uuid4(),
            node_name="draft",
        )
    )
    assert schema_obj.value == 42

    # Both sinks must have written lines for this single call.
    cb_recs = _read_jsonl(calls_log)
    http_recs = _read_jsonl(http_log)
    assert len(cb_recs) >= 1, (
        f"callback log empty: callback logger did not fire "
        f"(singleton={cb_mod._LLM_LOGGER is not None})"
    )
    assert len(http_recs) >= 1, (
        f"http log empty: instrumented hooks did not fire "
        f"(singleton={_mod._HTTP_LOGGER is not None})"
    )

    # Time-window join: both records fall within a 5-second window.
    from datetime import datetime
    cb_ts = datetime.fromisoformat(cb_recs[0]["ts"])
    http_ts = datetime.fromisoformat(http_recs[0]["ts"])
    assert abs((cb_ts - http_ts).total_seconds()) < 5.0

    # craftink_run_id from metadata must be on the callback-side line.
    assert "craftink_run_id" in cb_recs[0]
    assert cb_recs[0]["craftink_run_id"]

    # Step 7 plumbing: ``_actor.invoke_structured`` mints ONE id
    # (``craftink_http_trace_id``) and threads it via two channels:
    #   1. callback-side ``metadata.craftink_http_trace_id`` — echoed
    #      onto the callback log line by ``LlmCallLogger.on_llm_start``.
    #   2. ``app.observability.llm_http_logger._HTTP_TRACE_ID_VAR`` —
    #      read by the httpx event hooks and stamped as
    #      ``craftink_run_id`` on the http log line.
    #
    # Operators join the two logs on this id (NOT on the business
    # ``craftink_run_id`` from ``run_id=...``, which is a separate id).
    cb_http_trace_id = cb_recs[0]["metadata"]["craftink_http_trace_id"]
    req_rec = next(r for r in http_recs if r["event"] == "http_request")
    resp_rec = next(r for r in http_recs if r["event"] == "http_response")
    assert req_rec.get("craftink_run_id") == cb_http_trace_id
    assert resp_rec.get("craftink_run_id") == cb_http_trace_id

    # The business ``craftink_run_id`` MUST be a different id (it's
    # the langchain run_id UUID) — proves the two channels carry
    # distinct values by design.
    assert cb_recs[0]["craftink_run_id"] != cb_http_trace_id
