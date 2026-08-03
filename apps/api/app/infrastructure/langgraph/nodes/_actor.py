"""Shared actor helper for the reflection-graph nodes (US5 refactor).

Every actor node (draft / reflect / rewrite) does the same thing against a
langchain ``BaseChatModel``:

  1. ``bind_tools([Schema])`` with ``tool_choice`` forced to that schema, so
     the model emits a structured tool-call instead of free-form JSON (this
     is the fix for ``ai_score=None`` — tool-calling forces the schema, so the
     field can no longer go missing the way it did when GLM stuffed the JSON
     into ``reasoning_content`` and we only read ``message.content``).
  2. Parse the tool-call with ``PydanticToolsParser``.
  3. On a parse/schema failure, build a **field-path-specific** corrective
     message and retry (``ResponderWithRetries`` pattern from
     react-agent-reflexion). The corrective message lists the offending
     fields with their Pydantic error text so the model can correct the
     concrete fields, not guess.

**Thinking is NORMALIZED, not forwarded.** The model's reasoning is
relocated by the provider adapter — ``invoke_structured`` calls
``adapter.normalize(ai)`` right after each ``ainvoke``: MiniMax-style
``<think>…</think>`` is lifted out of ``content`` into
``additional_kwargs["reasoning_content"]`` (GLM already puts it there), so
content stays clean. Because langchain's whitelist serializer never sends
``additional_kwargs``, raw CoT never re-enters the conversation — not on
retry and not via the node into the messages channel. This keeps
FR-013/FR-025 compliance trivial: raw CoT never leaks to the reviewer UI.
Reflection continuity across rounds is carried by the structured
``reflection_summary`` field, which already lives on the actor's AIMessage
tool-call (the next actor sees it as part of the conversation).

**Retry anchoring is avoided.** The previous implementation appended the
malformed ``AIMessage`` and a synthetic ``ToolMessage`` to ``convo`` for
the next attempt. That caused the model to keep editing its own broken
JSON rather than producing a fresh tool-call (see the
``DraftArticle`` ``content_md`` dict-vs-str failure on 2026-07-22 18:01:47
in ``llm-http.log``). The current implementation re-sends the original
``messages`` list and appends a single corrective ``HumanMessage`` on
retry; the failed ``AIMessage`` and the prior ``ToolMessage`` are NOT
re-fed.

``invoke_structured`` returns the parsed pydantic object plus the raw
``AIMessage`` (the node appends the AIMessage to the messages channel so the
ToolNode can dispatch its retrieval_queries and the next actor sees the full
trajectory). Per-call token usage is pulled from ``AIMessage.usage_metadata``
for FR-020.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
)
from langchain_core.output_parsers.openai_tools import PydanticToolsParser
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from app.adapters.llm.reasoning import DEFAULT_ADAPTER, ProviderAdapter
from app.domain.shared.errors import ValidationError
from app.observability.llm_call_logger import LlmCallLogger


# ---- Retry feedback tunables ----

#: Maximum number of pydantic error issues to surface in the corrective
#: message. Past this we cap with "..." to keep the message bounded.
_MAX_RETRY_ISSUES = 5

#: Per-issue ``msg`` truncation in characters. Pydantic v2's ``msg`` is
#: usually short ("Input should be a valid string") but can include
#: ``input_value={...}`` repr; cap to keep the corrective message readable.
_ISSUE_MSG_MAX = 200

#: Overall corrective message truncation in characters. Safety bound for
#: the ``HumanMessage`` content even when many issues bubble up.
_CORRECTIVE_MAX = 1000


def _format_loc(loc: tuple[Any, ...]) -> str:
    """Format a pydantic error loc tuple as a dotted/subscripted path.

    >>> _format_loc(("paragraphs", 2, "content_md"))
    'paragraphs[2].content_md'
    >>> _format_loc(("ai_score",))
    'ai_score'
    """
    if not loc:
        return "<root>"
    parts: list[str] = []
    for i, seg in enumerate(loc):
        if isinstance(seg, int):
            parts.append(f"[{seg}]")
        else:
            if i == 0:
                parts.append(str(seg))
            else:
                parts.append(f".{seg}")
    return "".join(parts)


def _format_validation_issues(err: Exception) -> list[str]:
    """Extract human-readable field-path issues from a pydantic ValidationError.

    Returns a list of strings of the form ``"Field 'paragraphs[2].content_md':
    Input should be a valid string"``, capped at ``_MAX_RETRY_ISSUES`` entries
    and ``_ISSUE_MSG_MAX`` chars per ``msg``. Non-pydantic exceptions return
    an empty list — the caller falls back to a generic error message in that
    case.
    """
    if not isinstance(err, PydanticValidationError):
        return []
    out: list[str] = []
    for issue in err.errors():
        path = _format_loc(tuple(issue.get("loc", ())))
        msg = str(issue.get("msg", "validation error"))[:_ISSUE_MSG_MAX]
        out.append(f"Field '{path}': {msg}")
        if len(out) >= _MAX_RETRY_ISSUES:
            break
    return out


def _build_corrective_message(tool_name: str, err: Exception) -> HumanMessage:
    """Build a corrective HumanMessage describing which fields failed schema
    validation. The model sees this on the next attempt instead of its own
    malformed tool-call, which avoids the previous anchoring problem.
    """
    issues = _format_validation_issues(err)
    if issues:
        body = (
            f"上一次调用 {tool_name} 的结构化输出未通过 schema 校验，"
            "请按以下字段约束重新调用同一工具，不要修改其他字段，"
            "不要输出自由文本：\n"
            + "\n".join(f"- {line}" for line in issues)
        )
        # Per-tool hint for the specific failure mode that bit us on
        # 2026-07-22 18:01:47: LLM emitting JSON objects inside a string
        # field (paragraphs[*].content_md) instead of a Markdown string.
        if "DraftArticle" in tool_name or "RewriteArticle" in tool_name:
            body += (
                "\n特别注意：content_md 必须是 Markdown 字符串，"
                "禁止把 JSON object / array / 嵌套结构嵌入此字段。"
            )
    else:
        # Non-pydantic error (parser returned no tool-call, transport error,
        # etc.). Fall back to a generic corrective message so the model still
        # gets actionable feedback.
        body = (
            f"上一次调用 {tool_name} 失败（{type(err).__name__}: {str(err)[:200]}）。"
            "请重新调用同一结构化工具，严格按工具定义的字段与类型输出。"
        )
    if len(body) > _CORRECTIVE_MAX:
        body = body[: _CORRECTIVE_MAX - 3] + "..."
    return HumanMessage(content=body)


async def invoke_structured(
    provider: BaseChatModel,
    schema: type[BaseModel],
    messages: list[BaseMessage],
    *,
    tool_name: str,
    max_retries: int = 3,
    system_prompt: str | None = None,
    run_id: uuid.UUID | None = None,
    node_name: str | None = None,
    log_extra: dict[str, Any] | None = None,
    adapter: ProviderAdapter | None = None,
    task_id: uuid.UUID | None = None,
) -> tuple[BaseModel, AIMessage]:
    """Force a structured tool-call, parse it, retry on schema failure.

    Returns ``(parsed_schema_instance, ai_message)``. The AIMessage carries
    the tool-call (with the schema's fields incl. ``retrieval_queries``) so
    the caller can append it to the messages channel — the ToolNode then
    dispatches it to retrieval by name. Provider reasoning is normalized in
    place right after each ``ainvoke`` via the ``adapter`` argument (see the
    module docstring).

    When ``system_prompt`` is given, a transient ``SystemMessage`` carrying
    that text is prepended to the conversation sent to the model —
    input-shaping only. It does NOT mutate the caller's ``messages`` list
    and is NOT appended to the messages channel; only the returned
    ``AIMessage`` lands there. Each actor passes its own role-specific
    system (built via ``build_system_message(state, role)``) so the
    per-actor identity + rubric live in the system prompt, not a separate
    HumanMessage.

    ``run_id`` / ``node_name`` / ``log_extra`` are forwarded to the LLM-call
    audit log via LangChain's ``config.metadata`` channel. They are all
    optional and purely observational — the call signature stays
    backward-compatible for unit tests that don't pass them.

    **Retry anchoring is avoided.** On failure, the next attempt re-sends
    ``[system, *original_messages, corrective_human]``. The failed
    ``AIMessage`` and any prior ``ToolMessage`` are NOT re-fed. This breaks
    the model out of "edit my own broken JSON" loops.

    Raises ``ValidationError`` if the model cannot produce a schema-conformant
    call within ``max_retries`` attempts. The final error has the
    field-path issues attached via ``__notes__`` so logging / Sentry can
    surface them without re-parsing.
    """
    parser = PydanticToolsParser(tools=[schema])
    bound = provider.bind_tools([schema], tool_choice=tool_name)

    # The caller's ``messages`` list is the stable conversation context.
    # We re-derive ``convo`` on every attempt so we can append the
    # corrective message without polluting the caller's list or the
    # messages channel.
    base_convo: list[BaseMessage] = list(messages)
    last_ai: AIMessage | None = None
    last_err: Exception | None = None
    # FR-020 elapsed time accumulates across retries so the persisted usage
    # metric reflects the full cost of producing a valid tool-call, not
    # just the last successful attempt.
    elapsed_ms_total = 0

    # Step 7 plumbing — mint one ``craftink_http_trace_id`` per logical
    # call (NOT per retry attempt — every attempt reuses the same id so
    # the http log line and the callback log line join on it). We thread
    # it through TWO channels:
    #
    #   1. ``invoke_config["metadata"]["craftink_http_trace_id"]`` —
    #      ``LlmCallLogger.on_llm_start`` echoes the full metadata dict
    #      onto the callback-side line (under ``record.metadata``).
    #   2. ``app.observability.llm_http_logger._HTTP_TRACE_ID_VAR`` —
    #      a contextvar set for the duration of the ``ainvoke`` so the
    #      httpx event hook (``_on_request``) can stamp the same id as
    #      ``craftink_run_id`` on the http-side line.
    #
    # We chose contextvars over an HTTP header because langchain's
    # ``Runnable`` does NOT expose ``with_headers`` in this version and
    # building a custom httpx Transport to inject headers would couple
    # the call site to transport internals. The contextvar is async-safe
    # and zero-cost on the hot path; the context manager guarantees the
    # token is reset even on retry-attempt exceptions.
    #
    # Operators join the two logs deterministically on this id instead
    # of by time-window + URL. See ``llm_http_logger.py`` module
    # docstring §"Joining ``llm-calls.log`` ↔ ``llm-http.log``".
    from app.observability.llm_http_logger import _REASONING_BY_TRACE, http_trace_id_scope

    http_trace_id = uuid.uuid4().hex

    # Build the LangChain ``config`` once — it carries both the LLM-call
    # audit callback and our business metadata (run_id / node_name / extra).
    # We attach the callback here (not at the model factory) so the
    # connectivity probe and the deterministic stand-in don't pick it up.
    metadata: dict[str, Any] = {"craftink_http_trace_id": http_trace_id}
    if run_id is not None:
        metadata["craftink_run_id"] = str(run_id)
    if node_name is not None:
        metadata["craftink_node_name"] = node_name
    if log_extra:
        metadata.update(log_extra)
    invoke_config: dict[str, Any] = {"callbacks": [LlmCallLogger.get()]}
    if metadata:
        invoke_config["metadata"] = metadata

    corrective: HumanMessage | None = None
    for attempt in range(max_retries):
        # Re-derive the conversation on every attempt:
        #   - ``[system, *base_convo]`` (or just ``base_convo`` if no system)
        #   - plus the corrective message from the previous failure (if any).
        # We deliberately do NOT append the failed ``AIMessage`` or any prior
        # ``ToolMessage`` — that would let the model keep editing its own
        # broken JSON instead of producing a fresh tool-call.
        convo: list[BaseMessage] = list(base_convo)
        if system_prompt:
            convo = [SystemMessage(content=system_prompt), *convo]
        if corrective is not None:
            convo.append(corrective)

        t0 = time.perf_counter()
        # Activate the http trace id contextvar for the duration of the
        # ainvoke so the httpx event hook (``_on_request``) reads the
        # same id we're about to stamp on the callback log line via
        # ``metadata["craftink_http_trace_id"]``. ``Token`` semantics
        # guarantee isolation across concurrent tasks / retry attempts.
        with http_trace_id_scope(
            http_trace_id, str(task_id) if task_id else None
        ):
            ai = await bound.ainvoke(convo, config=invoke_config)
        # Normalize provider reasoning (US5 follow-up — MiniMax leak fix):
        # relocate MiniMax-style <think>…</think> out of content into
        # additional_kwargs["reasoning_content"] so it is never re-fed to
        # the LLM. Even though we no longer re-feed the prior ``AIMessage``
        # to the model, we still normalize so the returned ``ai`` is safe
        # for the caller to append to the messages channel (langchain's
        # whitelist serializer drops additional_kwargs, and content is now
        # clean). One call covers the success return and the node append.
        # Idempotent; a no-op on providers whose reasoning already lives on
        # the canonical key (GLM) or on content that carries no <think>.
        ai = (adapter or DEFAULT_ADAPTER).normalize(ai)
        # langchain_openai 1.3.5 drops reasoning_content during AIMessage
        # construction; the llm_http_logger response hook rescued it into
        # _REASONING_BY_TRACE keyed by http_trace_id. Pop it here (so the dict
        # doesn't grow) and inject onto the AIMessage so reasoning_from() can
        # surface it onto the stage row (single-user project, verbatim).
        _rescued_reasoning = _REASONING_BY_TRACE.pop(http_trace_id, None)
        if _rescued_reasoning:
            ai.additional_kwargs["reasoning_content"] = _rescued_reasoning
        elapsed_ms_total += int((time.perf_counter() - t0) * 1000)
        last_ai = ai
        try:
            parsed = parser.invoke(ai)
            if parsed:
                # Stash elapsed on the AIMessage so usage_from() can pick it
                # up without a separate channel.
                setattr(ai, "_craftink_elapsed_ms", elapsed_ms_total)
                return parsed[0], ai
            last_err = ValidationError(f"{tool_name}: parser returned no tool-call")
        except Exception as exc:  # noqa: BLE001 — schema mismatch / parse error
            last_err = exc
        # Build the corrective message for the NEXT attempt. The failed
        # ``AIMessage`` and the prior ``ToolMessage`` are NOT appended to
        # ``convo`` (see the comment at the top of the loop). This is the
        # core "no anchoring" change vs. the previous implementation.
        corrective = _build_corrective_message(tool_name, last_err)

    # All retries exhausted. Build a final error that carries the field-path
    # issues on ``__notes__`` so logging / Sentry can show "what went wrong"
    # without re-running pydantic parsing.
    issue_lines = _format_validation_issues(last_err) if last_err else []
    final_msg = (
        f"LLM failed to produce a valid {tool_name} after {max_retries} attempts: {last_err}"
    )
    final = ValidationError(
        final_msg,
        details={"tool": tool_name, "last_error": str(last_err) if last_err else None},
    )
    if issue_lines:
        # ValidationError is a DomainError; attach via ``__notes__`` (a
        # pydantic-style debug aid that BaseException supports natively).
        # Sentry's before_send and our JSON log renderer both surface
        # ``__notes__`` automatically.
        final.__notes__ = issue_lines  # type: ignore[attr-defined]
    raise final


def usage_from(ai_message: AIMessage) -> dict[str, int] | None:
    """Extract a normalized usage dict from an AIMessage for FR-020.

    langchain populates ``usage_metadata`` ({input_tokens, output_tokens,
    ``total_tokens``) on every provider response. Returns None when absent so the
    node can skip appending an empty entry. For reasoning models the
    output_tokens figure INCLUDES the thinking-mode tokens.

    ``elapsed_ms`` is captured locally by ``invoke_structured`` (sum across
    retries) and stashed on the AIMessage; we surface it here so the
    recorder can persist it on the same row as the token counts. FR-020
    wants token + elapsed in one shot — the UI's "累计耗时" tile reads from
    the same SQL aggregate.
    """
    um = getattr(ai_message, "usage_metadata", None)
    if not isinstance(um, dict):
        return None
    try:
        elapsed_ms = int(getattr(ai_message, "_craftink_elapsed_ms", 0) or 0)
        # Prompt-cache hits: langchain normalizes the openai-style
        # ``prompt_tokens_details.cached_tokens`` onto
        # ``input_token_details.cache_read``. Absent → 0 (provider / model
        # without prompt caching). Drives the stage UI's 缓存率
        # (cached_tokens / prompt_tokens).
        input_details = um.get("input_token_details") or {}
        cached_tokens = int(input_details.get("cache_read", 0) or 0)
        return {
            "prompt_tokens": int(um.get("input_tokens", 0)),
            "completion_tokens": int(um.get("output_tokens", 0)),
            "total_tokens": int(um.get("total_tokens", 0)),
            "cached_tokens": max(0, cached_tokens),
            "elapsed_ms": max(0, elapsed_ms),
        }
    except (TypeError, ValueError):
        return None


def reasoning_from(ai_message: AIMessage) -> str | None:
    """Pull the normalized CoT (``additional_kwargs["reasoning_content"]``)
    off an AIMessage — the canonical landing spot after provider
    normalization (see ``app/adapters/llm/reasoning.py`` REASONING_KEY).
    Returns None when the provider produced no reasoning or it is empty.

    No redaction here: single-user project (user decision 2026-07). The
    value is persisted verbatim on the ``TaskRunStage`` row.
    """
    ak = getattr(ai_message, "additional_kwargs", None) or {}
    val = ak.get("reasoning_content")
    if isinstance(val, str) and val.strip():
        return val
    return None


__all__ = ["invoke_structured", "usage_from", "reasoning_from", "_format_validation_issues"]
