"""LLM call audit log — request + response, JSONL, file sink, no truncation.

Persists every real LLM call to a dedicated log file so ops can replay the
exact prompt / response when something goes wrong (e.g. GLM thinking mode
hides JSON in ``reasoning_content`` and the parser fails, or a tool-call
schema mismatch retries to exhaustion).

**Design notes**

  * Hooks in via LangChain's :class:`BaseCallbackHandler` —
    ``on_llm_start`` / ``on_llm_end`` / ``on_llm_error`` — so it captures
    every model invocation that passes ``config={"callbacks": [...]}`` to
    ``ainvoke``. We deliberately *don't* attach at the model factory layer:
    the connectivity probe (``ConnectivityTester``) and the deterministic
    stand-in (``DeterministicChatModel``) either skip callback plumbing
    altogether or never receive our config, so they don't pollute the file
    without any explicit allowlist logic.

  * One JSON object per line (``json.dumps(..., ensure_ascii=False,
    default=str)``). We **never truncate** — ``json.dumps`` has no length
    cap, and the user-facing requirement is "参数内容和响应结果不要截断".

  * PII reuses the existing :class:`RedactingFilter` so api keys /
    bearer tokens that accidentally end up inside a prompt are scrubbed
    before they reach the file. Defence in depth: the upstream HTTP
    library never logs the Authorization header at INFO, so this only
    matters when a stray api_key leaks into a HumanMessage body. BUT
    :class:`RedactingFilter` operates on the final formatted string and
    its regex assumes flat ``key=value`` text — it cannot safely touch
    JSON structure. So we ALSO run :func:`_scrub_secrets` at the dict
    level before ``json.dumps``: any nested key named like
    ``openai_api_key`` (langchain's ``SecretStr`` serialises to a
    ``{"lc":1,"type":"secret",...}`` env-var pointer, not a real secret)
    is deleted outright. Without this, the filter's quote-eating regex
    corrupts the whole JSONL line into an unparseable mess. See the
    comment on :data:`_SENSITIVE_KEY_RE` for the full failure analysis.

  * Two ``craftink_run_id`` flavours flow through ``metadata``:
      - the LangChain UUID (``run_id`` kwarg) — always present, used as
        the join key between ``on_llm_start`` and ``on_llm_end``;
      - the business ``TaskRun.run_id`` / ``cmd.name`` — set by the caller
        under ``metadata["craftink_run_id"]`` so ops can grep by task.

Usage::

    from app.observability.llm_call_logger import install_llm_call_logger
    install_llm_call_logger(log_path=Path("var/log/llm-calls.log"))

**Related: sibling HTTP audit logger.** ``llm_http_logger.py`` writes
the **true wire bytes** (UTF-8 JSON bodies + scrubbed response bodies)
to ``var/log/llm-http.log`` via httpx ``event_hooks``. The two loggers
are independent layers with different visibility:

  * ``llm-calls.log`` (this file) — LangChain ``BaseCallbackHandler``
    view; receives structured ``messages`` and falls back to
    ``get_buffer_string`` text on the chat-model path; cannot see
    ``extra_body.thinking.type`` or the raw OpenAI Chat Completions
    JSON shape.
  * ``llm-http.log`` (sibling) — httpx transport boundary view; sees
    the exact bytes sent and returned, including vendor-specific
    fields the callback layer cannot see.

**Joining the two logs.** Without per-call plumbing, the join key is
``time window + url`` (a fresh ``trace_id`` UUID per HTTP request is
recorded on every line of ``llm-http.log``). For deterministic
correlation, both files carry ``craftink_run_id`` once Step 7 of the
HTTP-audit plan plumbs the metadata through the ``http_async_client``
header channel — see ``llm_http_logger.py`` module docstring for the
join recipe.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler


# Module-level logger singleton. ``install_llm_call_logger`` rebinds this
# on every call (idempotent — the underlying FileHandler is only created
# once). ``LlmCallLogger.get()`` falls back to installing with the default
# path on first use.
_LOGGER_NAME = "craftink.llm.calls"
_DEFAULT_LOG_PATH = Path("var/log/llm-calls.log")
_LLM_LOGGER: logging.Logger | None = None

# Sensitive dict-key matcher. We DELETE any top-level or nested dict key
# whose name contains one of these tokens BEFORE serialising the record.
# This is NOT redundant with :class:`RedactingFilter` — the two defend at
# different layers and a bug in 2026-07 (llm-calls.log) proved both are
# needed:
#
#   * ``RedactingFilter`` runs on the *final formatted string*. Its regex
#     assumes flat ``key=value`` / ``key: value`` text. When langchain
#     serialises a ``SecretStr`` constructor kwarg it emits the JSON
#     ``"openai_api_key": {"lc": 1, "type": "secret", ...}`` — and the
#     filter's ``["\']?`` swallows the key's closing quote + colon while
#     its value group eats the ``{``, rewriting the span to
#     ``openai_api_key=***"lc...`` and producing **unparseable JSON**.
#     The value isn't even a real secret — it's a pointer to an env var.
#     Any JSON key named ``openai_api_key`` corrupts the line regardless
#     of its value, because the filter eats structural quotes.
#
#   * So ``_scrub_secrets`` removes the key outright at the dict level,
#     before ``json.dumps`` ever runs. ``RedactingFilter`` is still
#     valuable for prompt *text* that accidentally embeds a literal
#     ``api_key=sk-...`` — there it substitutes inside a JSON string
#     value, which leaves JSON structure intact. The two compose:
#     logger scrubs keys (structural), filter scrubs values (textual).
_SENSITIVE_KEY_RE = re.compile(
    r"(?:api[-_]?key|api[-_]?token|access[-_]?token|refresh[-_]?token|"
    r"password|secret|openai[-_]?api[-_]?key|anthropic[-_]?api[-_]?key|"
    r"authorization)",
    re.IGNORECASE,
)


def _is_sensitive_key(key: Any) -> bool:
    """True iff ``key`` is a string whose name matches a secret field.

    Used only on dict keys (never on values) — a value of ``"secret"``
    under a benign key like ``type`` is left alone, which is what lets us
    recurse into langchain payloads without false positives.
    """
    return isinstance(key, str) and _SENSITIVE_KEY_RE.search(key) is not None


def _scrub_secrets(obj: Any) -> Any:
    """Recursively drop sensitive dict keys from a record before serialise.

    Returns a NEW structure (dict/list rebuilt); the caller's record is
    not mutated, which matters because ``on_llm_start`` stashes parts of
    the record into ``self._ctxs`` for the matching ``on_llm_end`` — we
    don't want scrubbing to perturb that stash. Lists and scalars pass
    through untouched; only dict keys are inspected.
    """
    if isinstance(obj, dict):
        return {
            k: _scrub_secrets(v) for k, v in obj.items() if not _is_sensitive_key(k)
        }
    if isinstance(obj, list):
        return [_scrub_secrets(item) for item in obj]
    return obj


def _now_iso() -> str:
    """UTC ISO-8601 timestamp with explicit timezone (no implicit local)."""
    return datetime.now(timezone.utc).isoformat()


def install_llm_call_logger(*, log_path: Path | str = _DEFAULT_LOG_PATH) -> logging.Logger:
    """Attach a UTF-8 FileHandler + redaction filter to the LLM-call logger.

    Idempotent: if the logger already has a FileHandler, this is a no-op
    for the handler. The returned logger is the same ``logging.Logger``
    instance ``LlmCallLogger`` writes to via ``logger.info(...)``.

    Failure mode is non-fatal — the function returns a logger regardless,
    but emits a warning on the *caller's* logger (``__name__``) if the
    file can't be opened (disk full, permission denied). Ops still get
    the console log; they just lose the per-call dump.
    """
    global _LLM_LOGGER
    log_path = Path(log_path)
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not any(isinstance(h, logging.FileHandler) for h in logger.handlers):
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(str(log_path), mode="a", encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(message)s"))
            # Local import keeps the module importable even when the
            # redaction filter has a syntax error during dev — a missing
            # filter is worse than a broken LLM logger.
            from app.observability.log_redaction import RedactingFilter

            handler.addFilter(RedactingFilter())
            logger.addHandler(handler)
        except Exception as exc:  # noqa: BLE001 — install must never raise
            logging.getLogger(__name__).warning(
                "LLM call logger install failed: %s", exc
            )
    _LLM_LOGGER = logger
    return logger


def serialize(record: dict[str, Any]) -> str:
    """Render a record as a single JSON line.

    No truncation (``json.dumps`` has no length limit by default — this
    is the explicit contract per user requirement). ``ensure_ascii=False``
    keeps Chinese / Cyrillic readable; ``default=str`` falls back to
    ``str(x)`` for anything JSON doesn't natively know (UUID, datetime,
    Path, Exception, ...) so a single weird field can't kill the whole
    log line.
    """
    return json.dumps(record, ensure_ascii=False, default=str)


class LlmCallLogger(BaseCallbackHandler):
    """LangChain callback that mirrors every LLM call into the audit log.

    The handler is **stateless across instances** — each instance owns a
    private ``_ctxs`` dict that maps LangChain's ``run_id`` (UUID) to the
    per-call context we captured in ``on_llm_start`` so ``on_llm_end``
    can replay it onto the response line. The ``LlmCallLogger.get()``
    classmethod returns a process-wide singleton, but tests can also
    ``LlmCallLogger()`` directly for isolated unit tests.

    Thread-safety note: LangChain callbacks are invoked synchronously
    per ``ainvoke`` call, so we don't need a lock around ``_ctxs`` —
    the start/end pair is sequential within one event loop task.
    """

    _singleton: "LlmCallLogger | None" = None

    def __init__(self) -> None:
        super().__init__()
        # langchain_run_id (str) -> request-side context (craftink_run_id,
        # node_name, round_index, ts of start). The presence of a key in
        # this dict is the single source of truth for "we logged the
        # request side of this run"; ``on_llm_end`` pops it to decide
        # whether to log the response. If start was skipped (Deterministic
        # stand-in, ``skip_log`` metadata) the key is never inserted, so
        # the matching end sees the missing entry and bails — no orphan
        # response lines, no extra bookkeeping.
        self._ctxs: dict[str, dict[str, Any]] = {}

    @classmethod
    def get(cls) -> "LlmCallLogger":
        """Return the process-wide singleton, lazy-installing the file sink."""
        if cls._singleton is None:
            if _LLM_LOGGER is None:
                install_llm_call_logger(log_path=_DEFAULT_LOG_PATH)
            cls._singleton = cls()
        return cls._singleton

    @classmethod
    def reset_singleton(cls) -> None:
        """Drop the cached singleton. Test-only — lets each test get a
        fresh ``_ctxs`` without leaking between cases."""
        cls._singleton = None

    # ------------------------------------------------------------------
    # LangChain callback hooks
    # ------------------------------------------------------------------

    def on_llm_start(  # noqa: D401
        self,
        serialized: dict[str, Any],
        prompts: list[str],
        *,
        run_id: Any,
        parent_run_id: Any = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        meta = dict(metadata or {})
        key = str(run_id) if run_id is not None else None

        # Opt-out escape hatch for future use (e.g. tracing the
        # connectivity probe if we ever decide to). Honoured before any
        # I/O so the cost of skipping is one dict lookup. The key is
        # NOT added to ``_ctxs`` so the matching ``on_llm_end`` bails
        # automatically — no orphan response lines.
        if meta.get("skip_log"):
            return

        # Skip the deterministic stand-in. It's the offline/test mock
        # (``DeterministicChatModel``), NOT a real LLM call — the user
        # explicitly opted out of logging it so the audit file stays
        # scoped to actual upstream traffic. Same ``_ctxs``-membership
        # mechanism as ``skip_log`` for end-side bail.
        if (serialized or {}).get("name") == "DeterministicChatModel":
            return

        ctx = {
            "ts": _now_iso(),
            "langchain_run_id": key,
            "craftink_run_id": meta.get("craftink_run_id"),
            "node_name": meta.get("craftink_node_name"),
            "round_index": meta.get("round_index"),
        }
        if key:
            self._ctxs[key] = ctx

        record: dict[str, Any] = {
            "event": "request",
            **ctx,
            "model": (serialized or {}).get("name"),
            "model_kwargs": (serialized or {}).get("kwargs", {}) or {},
            "prompts": list(prompts or []),
            "tags": list(tags or []),
            "metadata": meta,
        }
        self._emit(record)

    def on_llm_end(  # noqa: D401
        self,
        response: Any,
        *,
        run_id: Any,
        parent_run_id: Any = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        key = str(run_id) if run_id is not None else None
        # If on_llm_start decided NOT to log this run (Deterministic,
        # ``skip_log``, or our start side never ran), the key is absent
        # from ``_ctxs``. Pop returns ``None`` and we bail — no orphan
        # response, no double-log.
        ctx = self._ctxs.pop(key, None) if key else None
        if ctx is None:
            return

        out_gens: list[dict[str, Any]] = []
        # ``response.generations`` has had two shapes across langchain
        # majors — flat ``List[ChatGeneration]`` (1.x) and nested
        # ``List[List[ChatGeneration]]`` (0.x LLMResult-style). Inspect
        # the first element rather than relying on a version pin so we
        # don't break if langchain revs again.
        gens = getattr(response, "generations", None) or []
        chat_gens: list = []
        if gens and hasattr(gens[0], "message"):
            # langchain 1.x: ChatResult.generations = List[ChatGeneration]
            chat_gens = list(gens)
        elif gens and isinstance(gens[0], (list, tuple)):
            # langchain 0.x: LLMResult.generations = List[List[ChatGeneration]]
            # (or a pydantic iteration artifact we just skip).
            for batch in gens:
                if not isinstance(batch, (list, tuple)):
                    continue
                if len(batch) == 2 and isinstance(batch[0], str):
                    # pydantic (field_name, value) tuple — not a real batch
                    continue
                chat_gens.extend(batch)

        for gen in chat_gens:
            msg = getattr(gen, "message", None)
            if msg is None:
                continue
            tool_calls: list[dict[str, Any]] = []
            for tc in (getattr(msg, "tool_calls", None) or []):
                # ``args`` may be a JSON string (OpenAI wire format) or
                # a dict (langchain pre-parsed). Keep whichever the
                # model returned — no coercion that might lose data.
                args = tc.get("args") if isinstance(tc, dict) else None
                tool_calls.append(
                    {
                        "name": tc.get("name") if isinstance(tc, dict) else None,
                        "id": tc.get("id") if isinstance(tc, dict) else None,
                        "args": args,
                    }
                )
            out_gens.append(
                {
                    "content": str(getattr(msg, "content", "") or ""),
                    "tool_calls": tool_calls,
                    "response_metadata": dict(
                        getattr(msg, "response_metadata", None) or {}
                    ),
                    "usage_metadata": dict(
                        getattr(msg, "usage_metadata", None) or {}
                    ),
                }
            )

        raw_llm_output = getattr(response, "llm_output", None)
        record: dict[str, Any] = {
            "event": "response",
            "ts": _now_iso(),
            **ctx,
            "generations": out_gens,
            "raw_llm_output_keys": (
                sorted(raw_llm_output.keys())
                if isinstance(raw_llm_output, dict)
                else []
            ),
            "tags": list(tags or []),
        }
        self._emit(record)

    def on_llm_error(  # noqa: D401
        self,
        error: BaseException,
        *,
        run_id: Any,
        parent_run_id: Any = None,
        tags: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        key = str(run_id) if run_id is not None else None
        ctx = self._ctxs.pop(key, None) if key else None
        if ctx is None:
            return
        record: dict[str, Any] = {
            "event": "error",
            "ts": _now_iso(),
            **ctx,
            "error": str(error),
            "error_type": type(error).__name__,
            "tags": list(tags or []),
        }
        self._emit(record)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _emit(self, record: dict[str, Any]) -> None:
        """Write one JSONL line. Never raises — a broken sink must not
        take down the calling model invoke.

        Scrubbing runs here (not inside ``serialize``) so the caller's
        ``record`` dict is left intact — ``on_llm_start`` reuses parts of
        it for the per-run stash. ``_scrub_secrets`` returns a fresh dict.
        """
        logger = _LLM_LOGGER
        if logger is None:
            try:
                install_llm_call_logger(log_path=_DEFAULT_LOG_PATH)
                logger = _LLM_LOGGER
            except Exception:  # noqa: BLE001
                return
        if logger is None:
            return
        try:
            logger.info(serialize(_scrub_secrets(record)))
        except Exception:  # noqa: BLE001 — defensive: logger never breaks caller
            pass


__all__ = [
    "install_llm_call_logger",
    "serialize",
    "LlmCallLogger",
    "_scrub_secrets",
]