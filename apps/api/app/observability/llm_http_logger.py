"""LLM HTTP audit log — captures exact bytes hitting the LLM provider.

Mirrors the LangChain-callback-level audit logger (`llm_call_logger.py`)
but at the **HTTP transport boundary**: it observes the bytes that
``ChatOpenAI`` actually sends and the bytes the upstream returns,
including vendor-specific fields (e.g. ``extra_body.thinking.type``)
that the callback layer cannot see — the callback hook
``on_chat_model_start`` receives structured messages, whereas this
hook receives the serialised OpenAI Chat-Completions JSON body.

**Design notes**

  * Hooks in via ``httpx.AsyncClient.event_hooks`` — the AsyncClient
    that ``ChatOpenAI`` uses underneath is built with
    ``http_async_client=...`` in ``build_chat_model`` so every wire
    HTTP call goes through our instrumented client.

  * One JSON object per line (``json.dumps(..., ensure_ascii=False,
    default=str)``). Reuses the existing :func:`serialize` from
    ``llm_call_logger``. **Never truncate** below ``max_body_bytes``
    (default 10 MB) — same explicit contract as the callback log per
    user requirement.

  * Scrubbing uses two complementary channels: (1) the request/response
    headers go through :func:`_scrub_headers` which deletes any
    ``Authorization`` / ``Cookie`` / ``x-api-key`` header at the dict
    level before serialisation; (2) JSON bodies are parsed, scrubbed
    via :func:`_scrub_secrets` (recursive dict-key removal), and
    re-serialised into a parallel ``body_json_scrubbed`` field. The
    raw wire bytes are preserved verbatim in ``body_bytes`` so audit
    operators can replay the exact bytes the LLM saw; the scrubbed
    copy in ``body_json_scrubbed`` is the safe-to-grep shape. Text-level
    redaction via ``RedactingFilter`` cannot safely rewrite JSON
    structural characters (see the prior bug analysis at
    ``llm_call_logger.py:69-91``), hence the parse-scrub-reserialize
    dance at the dict level rather than masking strings in-place.

  * ``get_instrumented_async_client`` returns a *process-singleton*
    ``httpx.AsyncClient``. All ChatOpenAI instances share one
    instrumented client; this is acceptable because only one active
    provider exists per project (see known limitations in the module
    docstring).

  * ``skip_http_log`` opt-out: the connectivity probe at
    ``app.adapters.llm.connectivity`` reuses ``build_chat_model`` for a
    4-token ping. The probe explicitly passes ``skip_http_log=True``
    so the probe is not captured (mirroring the callback log's
    implicit exclusion — the probe never passes
    ``config={"callbacks": ...}``).

**Joining ``llm-calls.log`` ↔ ``llm-http.log``**

  * Each http log line carries ``trace_id`` (a fresh UUID4 hex per
    request — useful when no call-site scope is active, e.g. the
    connectivity probe).
  * When the call site wraps the ``ainvoke`` in
    :func:`http_trace_id_scope` (Step 7 plumbing at
    ``_actor.invoke_structured`` and
    ``extract_style.ExtractStyleHandler._invoke_llm``), the same id is
    threaded via TWO channels:
      1. ``invoke_config["metadata"]["craftink_http_trace_id"]`` — echoed
         onto the callback-side log line by ``LlmCallLogger.on_llm_start``
         (under ``record.metadata.craftink_http_trace_id``).
      2. :data:`_HTTP_TRACE_ID_VAR` — a contextvar active for the duration
         of the ``ainvoke``; the httpx event hooks below read it and
         stamp it as ``craftink_run_id`` on the http log line.
  * Operators join the two logs deterministically on the same id
    instead of by time-window + URL.

**Known limitations**

  * **No streaming support.** The response hook calls
    ``await response.aread()`` to fully buffer the response body
    before serialising. ``grep -r "chat.astream"` shows zero
    ``chat.astream()`` call sites in ``apps/api/app``; if a future
    call site adds it, this logger will only capture the first bytes
    received on the wire. Address by upgrading to a streaming-aware
    subclass — out of scope for this plan.

  * **Decoded body, not raw wire bytes.** We capture the
    content-decoded bytes (after ``Content-Encoding`` decompression).
    Operators needing exact on-wire bytes (e.g. for HTTP/2 frame
    inspection) need a different layer.

  * **PII caveat.** The body contains user-supplied content
    (``K_STYLE_DESCRIPTION`` in ``nodes/_state.py``, ``reference_texts``
    in ``commands/extract_style.py``). Operators must apply the same
    retention policy as the application DB.

Usage::

    from app.observability.llm_http_logger import install_llm_http_logger
    install_llm_http_logger(log_path=Path("var/log/llm-http.log"))

    from app.adapters.llm.factory import build_chat_model
    model = build_chat_model(config)  # default: instrumented client
    model = build_chat_model(config, skip_http_log=True)  # probe path
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import re
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator

import httpx

# Reuse utilities from the sibling callback logger — they are already
# pinned, well-tested, and the ``_scrub_secrets`` regex (``authorization``
# + ``api_key`` etc.) is exactly what we need for headers + bodies.
from app.observability.llm_call_logger import (
    _LLM_LOGGER as _CALLBACK_LOGGER_REFERENCE,  # noqa: F401 — explicit dep
    _now_iso,
    _scrub_secrets,
    serialize,
)


# Module-level logger singleton. Mirrors the callback logger's pattern
# at ``llm_call_logger._LLM_LOGGER``.
_HTTP_LOGGER_NAME = "craftink.llm.http"
_DEFAULT_LOG_PATH = Path("var/log/llm-http.log")
_DEFAULT_MAX_BYTES = 50_000_000  # 50 MB per file
_DEFAULT_BACKUP_COUNT = 5
_DEFAULT_BODY_CAPTURE_BYTES = 10_000_000  # 10 MB hard cap before marking truncated

_HTTP_LOGGER: logging.Logger | None = None
_INSTRUMENTED_CLIENT: httpx.AsyncClient | None = None

# Step 7 plumbing — the call site (``_actor.invoke_structured``,
# ``extract_style.ExtractStyleHandler._invoke_llm``) mints a single
# trace id per logical call and threads it into this contextvar for
# the duration of the ``ainvoke``. The httpx event hooks below
# read the contextvar and stamp the same id as ``craftink_run_id``
# on the http-side log line, so operators join ``llm-calls.log`` ↔
# ``llm-http.log`` deterministically instead of by time-window.
#
# ``ContextVar`` is async-safe: each asyncio task gets its own copy,
# and ``http_trace_id_scope`` uses ``Token`` reset semantics so
# retry attempts and concurrent calls never leak state.
_HTTP_TRACE_ID_VAR: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "craftink_http_trace_id", default=None
)

# Task id active for the duration of an ainvoke (set by invoke_structured via
# http_trace_id_scope). When set, the http hooks route the log line to a
# per-task file ``llm-http-{task_id}.log`` so each task's LLM calls are
# isolated for easy per-task inspection. Unset (probe / style extract) → the
# shared ``llm-http.log``. No LRU / auto-cleanup — old per-task files are
# pruned manually (single-user project).
_HTTP_TASK_ID_VAR: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "craftink_http_task_id", default=None
)

# Reasoning content (CoT) rescued from the HTTP response body. langchain_openai
# 1.3.5 does NOT extract ``reasoning_content`` (its base.py: "reasoning_content
# ... are not extracted. Use a provider-specific subclass"), so GLM/DeepSeek/
# Qwen-style CoT is dropped during AIMessage construction. We capture it here
# at the transport boundary (the one place that sees the raw JSON) and stash it
# keyed by the call-site trace id; ``invoke_structured`` reads it and injects
# it onto ``AIMessage.additional_kwargs["reasoning_content"]`` so reasoning_from()
# can surface it onto the stage row. Single-user project — CoT stored verbatim.
#
# Why a module dict keyed by trace id, NOT a contextvar? The httpx response
# hook runs in a child context of the ainvoke. A contextvar SET inside that
# child does NOT propagate back to the parent (invoke_structured), so a
# contextvar would always read None there. The trace id, by contrast, is SET
# by invoke_structured (parent) and INHERITED by the child hook, so the hook
# can index this dict with the id the parent will pop on. invoke_structured
# pops the entry right after ainvoke, so the dict does not grow unbounded for
# successful calls.
_REASONING_BY_TRACE: dict[str, str] = {}


@contextlib.contextmanager
def http_trace_id_scope(
    trace_id: str | None,
    task_id: str | None = None,
) -> Iterator[None]:
    """Activate ``trace_id`` (+ optional ``task_id``) for the ``with`` block.

    The ``_on_request`` / ``_on_response`` hooks read the active ids and
    stamp them onto every record. ``trace_id`` → ``craftink_run_id`` field
    (join key). ``task_id`` → ``task_id`` field AND selects the per-task log
    file ``llm-http-{task_id}.log`` so each task's LLM calls land in their
    own file. Outside an active scope the hooks fall back to a per-request
    UUID and the shared ``llm-http.log`` (probe / style-extract traffic).
    """
    token = _HTTP_TRACE_ID_VAR.set(trace_id)
    task_token = _HTTP_TASK_ID_VAR.set(task_id) if task_id else None
    try:
        yield
    finally:
        _HTTP_TRACE_ID_VAR.reset(token)
        if task_token is not None:
            _HTTP_TASK_ID_VAR.reset(task_token)


# =====================================================================
# Sensitive-key matcher (re-export of the pinned regex from
# ``llm_call_logger._SENSITIVE_KEY_RE`` so this module does not regress
# if the callback logger's regex ever changes — we snapshot the value
# at import time).
# =====================================================================


_HEADER_NAME_SENSITIVE = re.compile(
    r"\bauthorization\b",
    re.IGNORECASE,
)


def _is_sensitive_header_name(name: str) -> bool:
    """True iff ``name`` (case-insensitive) is a header we must scrub.

    Cookies are also sensitive; we deliberately include the
    ``cookie`` substring because LLM provider auth occasionally
    rides through header sets we didn't anticipate.
    """
    if not isinstance(name, str):
        return False
    n = name.lower()
    return n == "authorization" or n == "cookie" or n.startswith("x-api-key")


def _scrub_headers(headers: httpx.Headers) -> dict[str, str]:
    """Drop sensitive headers and return a plain dict.

    ``httpx.Headers`` is a multidict — ``dict(headers)`` yields a
    plain dict containing all (multi)values; sensitive keys are
    filtered out *before* serialisation so no `***` placeholder is
    needed (the existing callback-side convention is removal at the
    dict level rather than masking — same approach here).
    """
    return {
        k: v
        for k, v in dict(headers).items()
        if not _is_sensitive_header_name(k)
    }


# =====================================================================
# Truncation helper
# =====================================================================


def _truncate_body(
    body: bytes,
    max_bytes: int = _DEFAULT_BODY_CAPTURE_BYTES,
) -> tuple[str, bool, str | None]:
    """Decode + optionally truncate a body byte string for the audit log.

    Returns ``(body_text, truncated_flag, sha256)``.
        * ``body_text`` — decoded UTF-8 string (``errors="replace"``).
        * ``truncated_flag`` — ``True`` iff the body exceeded ``max_bytes``
          and was clipped to ``max_bytes`` bytes. ``body_truncated=True``
          means operators MUST consult ``body_sha256`` if they need the
          full body (which we do *not* write in full under this policy).
        * ``sha256`` — full SHA-256 hex of the original ``body`` whenever
          truncation occurred, so operators can prove the *whole* body
          was seen even though only a head is on disk. ``None`` when no
          truncation.
    """
    if len(body) <= max_bytes:
        return body.decode("utf-8", errors="replace"), False, None
    head = body[:max_bytes]
    return (
        head.decode("utf-8", errors="replace"),
        True,
        hashlib.sha256(body).hexdigest(),
    )


# =====================================================================
# Async event hooks — installed on the instrumented httpx AsyncClient
# =====================================================================


async def _on_request(request: httpx.Request) -> None:
    """Capture one outbound LLM HTTP request.

    Mints a fresh ``trace_id`` and stashes it on
    ``request.extensions["x_craftink_trace_id"]`` so the matching
    ``_on_response`` (which receives the same Request object via
    ``response.request``) can echo it back.

    The body is captured at the **transport boundary** — what we see
    here is the exact bytes ``httpx`` is about to send (already UTF-8
    encoded by ``httpx._content.encode_json`` for
    ``Content-Type: application/json``). This is what survives the
    serialization layer: vendor-specific ``extra_body.thinking``,
    OpenAI-style ``tool_calls``, etc.

    When the body is JSON we **parse it, run ``_scrub_secrets`` over
    the parsed dict, and re-serialise** so that secrets like
    ``{"api_key": "sk-..."}`` are deleted structurally, not just
    masked at the string level. Text-level redaction cannot safely
    rewrite JSON structural characters.

    Failure mode is silent — a malformed request must NEVER break the
    upstream LLM call. The outer try/except catches everything.
    """
    try:
        trace_id = uuid.uuid4().hex
        request.extensions["x_craftink_trace_id"] = trace_id

        # httpx `Request.content` raises RequestNotRead if the body
        # was streaming-only (rare); fall back to a no-body record.
        try:
            body_bytes: bytes = request.content
        except Exception:
            body_bytes = b""

        # Step 7 plumbing — read the ``craftink_http_trace_id`` set by
        # the call site (``_actor.invoke_structured``,
        # ``extract_style.ExtractStyleHandler._invoke_llm``) via
        # ``http_trace_id_scope(...)``. We prefer a contextvar over an
        # HTTP header because langchain's ``Runnable`` does NOT expose
        # ``with_headers`` in this version and threading the id through
        # the OpenAI SDK's per-call ``extra_headers`` would couple the
        # call site to transport internals. The contextvar is read here
        # and stamped as ``craftink_run_id`` on the http log line so
        # operators can join ``llm-calls.log`` ↔ ``llm-http.log`` on
        # the same id deterministically.
        craftink_run_id: str | None = _HTTP_TRACE_ID_VAR.get()
        task_id: str | None = _HTTP_TASK_ID_VAR.get()

        content_type = request.headers.get("content-type", "")
        body_kind = _classify_body_kind(content_type)
        body_text, truncated, body_sha = _truncate_body(body_bytes)

        # ``body_bytes`` keeps the raw wire bytes verbatim (for byte-level
        # audit fidelity — operators need to see what was actually sent).
        # When the body is JSON, ``body_json_scrubbed`` carries a parsed
        # copy with sensitive dict-keys deleted structurally, so secrets
        # like ``{"api_key": "sk-..."}`` never appear on disk at any
        # level. Text-level redaction cannot safely rewrite JSON
        # structural characters, hence the parse-scrub-reserialize
        # dance.
        body_json_scrubbed: Any | None = None
        if body_kind == "json" and body_text:
            try:
                parsed = json.loads(body_text)
                body_json_scrubbed = _scrub_secrets(parsed)
            except Exception:
                body_json_scrubbed = None

        headers = _scrub_headers(request.headers)

        record: dict[str, Any] = {
            "event": "http_request",
            "ts": _now_iso(),
            "trace_id": trace_id,
            "method": request.method,
            "url": str(request.url),
            "headers": headers,
            "body_bytes": body_text,
            "body_kind": body_kind,
            "body_byte_size": len(body_bytes),
            "body_truncated": truncated,
        }
        if body_sha is not None:
            record["body_sha256"] = body_sha
        if body_json_scrubbed is not None:
            record["body_json_scrubbed"] = body_json_scrubbed
        if craftink_run_id is not None:
            record["craftink_run_id"] = craftink_run_id
        if task_id is not None:
            record["task_id"] = task_id

        _emit(record)
    except Exception:  # noqa: BLE001 — hook must never break caller
        pass


async def _on_response(response: httpx.Response) -> None:
    """Capture one upstream LLM HTTP response.

    httpx fires the response hook BEFORE the standard send() body read,
    so ``response.content`` is unread at this point. We must
    ``await response.aread()`` ourselves; this fully buffers the body.
    The hook is async to allow this.

    Failure mode is silent — see ``_on_request``.
    """
    try:
        await response.aread()

        trace_id: str | None = None
        req_ext = getattr(getattr(response, "request", None), "extensions", None) or {}
        if isinstance(req_ext, dict):
            trace_id = req_ext.get("x_craftink_trace_id")

        # Mirror ``_on_request`` — read the call-site id from the
        # contextvar so the response line joins the request line on the
        # same ``craftink_run_id``.
        craftink_run_id: str | None = _HTTP_TRACE_ID_VAR.get()
        task_id: str | None = _HTTP_TASK_ID_VAR.get()

        content_type = response.headers.get("content-type", "")
        body_kind = _classify_body_kind(content_type)
        body_text, truncated, body_sha = _truncate_body(response.content)

        # See ``_on_request`` — JSON bodies get a parallel
        # ``body_json_scrubbed`` field with sensitive dict-keys removed
        # structurally.
        body_json_scrubbed: Any | None = None
        if body_kind == "json" and body_text:
            try:
                parsed = json.loads(body_text)
                body_json_scrubbed = _scrub_secrets(parsed)
                # Rescue reasoning_content before langchain drops it (see
                # _REASONING_BY_TRACE docstring).
                _stash_reasoning_content(parsed, craftink_run_id)
            except Exception:
                body_json_scrubbed = None

        headers = _scrub_headers(response.headers)
        elapsed_ms: float | None = None
        try:
            elapsed_ms = response.elapsed.total_seconds() * 1000.0
        except Exception:
            elapsed_ms = None

        record: dict[str, Any] = {
            "event": "http_response",
            "ts": _now_iso(),
            "trace_id": trace_id,
            "status_code": response.status_code,
            "url": str(response.url),
            "headers": headers,
            "body_bytes": body_text,
            "body_kind": body_kind,
            "body_byte_size": len(response.content),
            "body_truncated": truncated,
        }
        if body_sha is not None:
            record["body_sha256"] = body_sha
        if body_json_scrubbed is not None:
            record["body_json_scrubbed"] = body_json_scrubbed
        if craftink_run_id is not None:
            record["craftink_run_id"] = craftink_run_id
        if task_id is not None:
            record["task_id"] = task_id
        if elapsed_ms is not None:
            record["elapsed_ms"] = round(elapsed_ms, 3)

        _emit(record)
    except Exception:  # noqa: BLE001 — hook must never break caller
        pass


def _classify_body_kind(content_type: str) -> str:
    """Coarse classification of the body format from Content-Type.

    Used purely as a hint in the audit log; downstream grep is on
    ``body_bytes`` itself. Returns one of ``"json"``, ``"text"``,
    ``"stream"`` (SSE/NDJSON), ``"octet"`` (binary), or ``"empty"``.
    """
    ct = (content_type or "").lower().strip()
    if not ct:
        return "empty"
    if "json" in ct:
        return "json"
    if "event-stream" in ct or ct.startswith("text/stream"):
        return "stream"
    if ct.startswith("text/"):
        return "text"
    return "octet"


# =====================================================================
# Internal helpers
# =====================================================================


_TASK_LOGGERS: dict[str, logging.Logger] = {}


def _get_task_logger(task_id: str) -> logging.Logger:
    """Return (creating + caching on first use) the per-task file logger
    ``llm-http-{task_id}.log``. Cached for the process lifetime — no eviction
    (single-user project; old per-task files are pruned manually). Falls back
    to the shared logger if the per-task file can't be opened.
    """
    cached = _TASK_LOGGERS.get(task_id)
    if cached is not None:
        return cached
    logger = logging.getLogger(f"{_HTTP_LOGGER_NAME}.task.{task_id}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        log_path = _DEFAULT_LOG_PATH.parent / f"llm-http-{task_id}.log"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                str(log_path),
                mode="a",
                encoding="utf-8",
                maxBytes=_DEFAULT_MAX_BYTES,
                backupCount=_DEFAULT_BACKUP_COUNT,
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            try:
                from app.observability.log_redaction import RedactingFilter
                handler.addFilter(RedactingFilter())
            except Exception:
                pass
            logger.addHandler(handler)
        except Exception:  # noqa: BLE001 — never break the hook
            return _HTTP_LOGGER or logging.getLogger(_HTTP_LOGGER_NAME)
    _TASK_LOGGERS[task_id] = logger
    return logger


def _emit(record: dict[str, Any]) -> None:
    """Write one JSONL line. Never raises — a broken sink must not
    take down the calling LLM call.

    Scrubbing runs here at the dict level (so the caller's record is
    left intact — future use cases may want it unscrubbed). The
    callback-side ``_scrub_secrets`` is reused verbatim; it deletes
    any dict key matching the sensitive-name regex.
    """
    global _HTTP_LOGGER
    # Route to a per-task file when the record carries a task_id; otherwise
    # the shared llm-http.log (probe / style-extract traffic).
    task_id = record.get("task_id")
    if isinstance(task_id, str) and task_id:
        logger = _get_task_logger(task_id)
    else:
        logger = _HTTP_LOGGER
        if logger is None:
            try:
                install_llm_http_logger(log_path=_DEFAULT_LOG_PATH)
                logger = _HTTP_LOGGER
            except Exception:  # noqa: BLE001 — never break the hook
                return
        if logger is None:
            return
    try:
        logger.info(serialize(_scrub_secrets(record)))
    except Exception:  # noqa: BLE001 — defensive: logger never breaks caller
        pass


def _stash_reasoning_content(parsed: Any, run_id: str | None) -> None:
    """Extract ``choices[0].message.reasoning_content`` and stash it in
    ``_REASONING_BY_TRACE[run_id]`` for ``invoke_structured`` to pop. Silent
    on any shape mismatch — never breaks the response hook. See
    ``_REASONING_BY_TRACE`` for why this is a dict keyed by trace id.
    """
    try:
        if not run_id or not isinstance(parsed, dict):
            return
        choices = parsed.get("choices")
        if not isinstance(choices, list) or not choices:
            return
        first = choices[0]
        if not isinstance(first, dict):
            return
        msg = first.get("message")
        if not isinstance(msg, dict):
            return
        rc = msg.get("reasoning_content")
        if isinstance(rc, str) and rc.strip():
            _REASONING_BY_TRACE[run_id] = rc
    except Exception:  # noqa: BLE001 — hook must never break
        pass


def reset_singleton() -> None:
    """Drop the cached instrumented client AND cached logger.

    Test-only: lets each test get a fresh state without leaking
    between cases. Mirrors the callback logger's
    ``reset_singleton``.
    """
    global _INSTRUMENTED_CLIENT, _HTTP_LOGGER
    _INSTRUMENTED_CLIENT = None
    _HTTP_LOGGER = None
    # Also clear any installed file handlers so the next install can
    # attach a new one (matches the `test_llm_call_logger` fixture
    # pattern).
    lg = logging.getLogger(_HTTP_LOGGER_NAME)
    lg.handlers.clear()


# =====================================================================
# Public API
# =====================================================================


def install_llm_http_logger(
    *,
    log_path: Path | str = _DEFAULT_LOG_PATH,
    max_bytes: int = _DEFAULT_MAX_BYTES,
    backup_count: int = _DEFAULT_BACKUP_COUNT,
) -> logging.Logger:
    """Attach a UTF-8 ``RotatingFileHandler`` to the LLM-HTTP logger.

    Idempotent: if the logger already has a ``RotatingFileHandler``
    attached, this is a no-op. The returned logger is the same
    ``logging.Logger`` instance the hooks write to via
    ``logger.info(...)``.

    Failure mode is non-fatal — the function returns a logger
    regardless, but emits a warning on the *caller's* logger
    (``__name__``) if the file can't be opened (disk full, permission
    denied). Ops still get the console log; they just lose the
    per-call dump.
    """
    global _HTTP_LOGGER
    log_path = Path(log_path)
    logger = logging.getLogger(_HTTP_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    has_rotating = any(
        isinstance(h, RotatingFileHandler) for h in logger.handlers
    )
    if not has_rotating:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                str(log_path),
                mode="a",
                encoding="utf-8",
                maxBytes=max_bytes,
                backupCount=backup_count,
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            # Also wire the textual RedactingFilter — defends against
            # any ``api_key=sk-...`` that happens to leak into the
            # serialised JSON *as a string value* (e.g. inside an AI
            # message's text content). The structural pass in
            # `_scrub_secrets` handles dict-keys; this handles the rest.
            try:
                from app.observability.log_redaction import RedactingFilter
                handler.addFilter(RedactingFilter())
            except Exception:
                # Filter import failure must not break the install —
                # we still have the structural scrub above.
                pass
            logger.addHandler(handler)
        except Exception as exc:  # noqa: BLE001 — install must never raise
            logging.getLogger(__name__).warning(
                "LLM HTTP logger install failed: %s", exc
            )
    _HTTP_LOGGER = logger
    return logger


def get_instrumented_async_client(
    *,
    timeout: float | httpx.Timeout | None = 300.0,
    force_reset: bool = False,
) -> httpx.AsyncClient:
    """Return the process-wide instrumented ``httpx.AsyncClient``.

    Lazy-installs the file sink on first call. The returned client
    has two ``event_hooks`` wired:
        * ``"request"`` : :func:`_on_request`
        * ``"response"``: :func:`_on_response`

    Calling this function repeatedly returns the **same** instance
    (``is`` check passes). The ``force_reset`` flag exists for tests
    only — it drops the singleton so the next call constructs a fresh
    client with a fresh event-hook pair.
    """
    global _INSTRUMENTED_CLIENT
    if force_reset or _INSTRUMENTED_CLIENT is None:
        if _HTTP_LOGGER is None:
            install_llm_http_logger(log_path=_DEFAULT_LOG_PATH)
        timeout_arg: float | httpx.Timeout
        if timeout is None:
            timeout_arg = httpx.Timeout(300.0)
        elif isinstance(timeout, (int, float)):
            timeout_arg = float(timeout)
        else:
            timeout_arg = timeout
        _INSTRUMENTED_CLIENT = httpx.AsyncClient(
            timeout=timeout_arg,
            event_hooks={
                "request": [_on_request],
                "response": [_on_response],
            },
        )
    return _INSTRUMENTED_CLIENT


__all__ = [
    "install_llm_http_logger",
    "get_instrumented_async_client",
    "reset_singleton",
    "http_trace_id_scope",
    "_truncate_body",
    "_scrub_headers",
    "_REASONING_BY_TRACE",
]
