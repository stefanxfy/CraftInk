"""OptimizeStyle command (US2+ / 2026-07-29 reversal — Step 10).

The "AI Optimize" flow on the Style Detail page: take the user's free-form
hint + the current version's description, ask the LLM to rewrite the
description according to the hint, return the result as a candidate. The
candidate is NOT persisted — the caller (frontend) previews it, edits
freely, then commits via ``POST /v1/styles/{id}/versions`` with
``source: 'AI'`` and ``set_as_current: <checkbox>``.

Why two-step (no persist here)?

The same dual-write bug that motivated the 2026-07-29 reversal (the
2026-07-24 deversion) would recur if this handler wrote a new version
directly. The frontend MUST let the user preview + edit + opt-out of
"set as current" before the version row exists; auto-creating on first
LLM reply makes the discard path a manual DB delete. Two-step mirrors
the extract_style contract (which the frontend already uses successfully)
so the user's mental model is identical.

Prompt template:

  * System: ``prompt.optimize_style.system`` (admin-editable, default in
    the registry). The contract is the same free-form Markdown shape as
    extract_style — the LLM reply is carried verbatim into
    ``StyleDescription.raw`` and the route forwards it to the caller.
    No structured-output parse, so admin rewrites that emit Markdown
    don't break the flow (the extract_style 422 regression was the
    structural argument for this contract).
  * User: a short framing prompt that includes the style name + the
    current description + the user's hint. The current description is
    NOT replaced — we tell the LLM "rewrite a fresh description based
    on the hint" so the user can compare current vs. optimized
    side-by-side in the preview.

Plumbing mirrors extract_style §``_invoke_llm``:

  * ``max_tokens`` + ``temperature=0.3`` bound onto the chat model.
  * ``thinking`` payload plumbed via ``extra_body`` (NOT
    ``model_kwargs``); preset-aware so GLM and MiniMax both produce
    valid payloads.
  * ``http_trace_id_scope`` + ``LlmCallLogger.get()`` so the http-side
    log line and the callback-side log line share one trace id.
  * ``craftink_node_name="optimize_style"`` so the audit log can
    distinguish optimize calls from extract calls.

The handler does NOT touch any repository (no persist, no event). The
route layer is responsible for the preceding 404 / "no current version"
guards (so the LLM only fires when the style is genuinely optimizable).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import httpx
import openai
from langchain_core.messages import HumanMessage, SystemMessage

from app.adapters.llm.error_translate import translate_llm_error
from app.domain.shared.errors import ValidationError
from app.infrastructure.prompts.cache import cache as prompt_cache
from app.observability.llm_call_logger import LlmCallLogger


# Allowed values for the LLM's "max_tokens" budget on optimize. Mirrors
# the bounds on ``OptimizeStyleBody.max_tokens`` in
# ``app/adapters/http/dto/styles.py`` so a misuse surfaces at the route
# layer (422) before the LLM call.
_OPTIMIZE_MAX_TOKENS_MIN = 64
_OPTIMIZE_MAX_TOKENS_MAX = 8192
_OPTIMIZE_MAX_TOKENS_DEFAULT = 2048

# Free-form Markdown contract — same as extract_style. The handler
# returns the LLM's reply verbatim into ``StyleDescription.raw``;
# callers (route → frontend → preview) display it as text.
_OPTIMIZE_TEMPERATURE = 0.3


# System prompt — sourced from the admin-editable prompt cache. Same
# pattern as extract_style: function form preserves call sites, while
# cache miss / pref-lifespan boot falls back to the registry default so
# the writing pipeline never crashes on a prompt miss.
def _system_prompt() -> str:
    return prompt_cache.get("prompt.optimize_style.system")


@dataclass
class OptimizeStyleCommand:
    """Inputs for one optimize call.

    The handler composes the system prompt from the admin-editable
    template and a user prompt that frames the style + current
    description + the user's hint. ``style_name`` and
    ``current_description`` are resolved by the route layer (404 there
    if either is missing) so the handler can assume both are non-empty.
    """

    style_name: str
    current_description: str
    user_input_text: str
    max_tokens: int = _OPTIMIZE_MAX_TOKENS_DEFAULT
    enable_thinking: bool | None = None
    preset_key: str | None = None


class StyleDescription:
    """Lightweight value object for the optimize output.

    Mirrors ``extract_style.StyleDescription`` (the value type used by
    both extract and optimize produces a single ``raw`` text block). The
    route calls ``description.as_prompt()`` to obtain the string the
    frontend previews; future versions may add structured fields
    (``features``, ``avoid``) without breaking the route shape.
    """

    __slots__ = ("raw",)

    def __init__(self, raw: str) -> None:
        self.raw = raw

    def as_prompt(self) -> str:
        return self.raw

    def __eq__(self, other: object) -> bool:
        if isinstance(other, StyleDescription):
            return self.raw == other.raw
        return NotImplemented

    def __repr__(self) -> str:
        return f"StyleDescription(raw={self.raw[:40]!r}...)"


class OptimizeStyleHandler:
    """AI Optimize handler.

    The ctor accepts a chat-model instance so callers can inject a real
    model (the route uses ``LlmProviderFactory.build_chat_model(config)``)
    or a fake for unit tests. The handler does NOT touch any repository
    and does NOT emit events — it is pure computation.
    """

    __slots__ = ("_chat_model",)

    def __init__(self, chat_model: Any) -> None:
        self._chat_model = chat_model

    async def handle(self, cmd: OptimizeStyleCommand) -> StyleDescription:
        # Defence-in-depth: the route layer rejects empty style_name /
        # missing current_version with 404 before invoking us, but if a
        # future caller forgets, surface a 422 instead of an empty
        # prompt being sent to the LLM.
        if not cmd.style_name or len(cmd.style_name) > 120:
            raise ValidationError(
                "style_name must be 1..120 chars",
                details={"length": len(cmd.style_name) if cmd.style_name else 0},
            )
        if not cmd.current_description:
            # The plan's "no current version" guard fires at the route
            # layer already; this is a backstop for a future caller that
            # bypasses the route.
            raise ValidationError(
                "current_description must be non-empty to optimize",
                details={"length": len(cmd.current_description)},
            )
        if not cmd.user_input_text or len(cmd.user_input_text) > 4000:
            raise ValidationError(
                "user_input_text must be 1..4000 chars",
                details={"length": len(cmd.user_input_text) if cmd.user_input_text else 0},
            )
        if not (
            _OPTIMIZE_MAX_TOKENS_MIN
            <= cmd.max_tokens
            <= _OPTIMIZE_MAX_TOKENS_MAX
        ):
            raise ValidationError(
                f"max_tokens must be in [{_OPTIMIZE_MAX_TOKENS_MIN}..{_OPTIMIZE_MAX_TOKENS_MAX}]",
                details={"value": cmd.max_tokens},
            )

        return await self._invoke_llm(cmd)

    async def _invoke_llm(self, cmd: OptimizeStyleCommand) -> StyleDescription:
        """Call the chat model and carry its free-form reply into a
        StyleDescription (``raw``)."""
        # User prompt: name + current description + user hint. The
        # current description is INCLUDED so the LLM has the source of
        # truth to rewrite from — without it the LLM would either
        # invent a fresh description (drift) or refuse to act.
        user_prompt = (
            f"风格名称：{cmd.style_name}\n\n"
            f"当前风格描述：\n{cmd.current_description}\n\n"
            f"用户改进方向：{cmd.user_input_text}\n\n"
            "请基于以上信息，输出一份优化后的完整风格描述。"
        )

        messages = [SystemMessage(content=_system_prompt()), HumanMessage(content=user_prompt)]

        # Per-call overrides bound onto the model. max_tokens + temperature
        # are standard invoke-level kwargs. thinking is plumbed via OpenAI's
        # per-request ``extra_body`` channel (NOT ``model_kwargs``, which
        # would explode with
        # ``AsyncCompletions.create() got an unexpected keyword argument 'thinking'``);
        # non-GLM providers ignore unknown extra_body keys, so the same
        # payload ships safely to any OpenAI-API-compatible endpoint. The
        # actual ``thinking.type`` is decided per preset via
        # ``presets.thinking_mode_for`` — GLM wants ``"enabled"``, MiniMax
        # only accepts ``"adaptive" | "disabled"`` — so MiniMax with the
        # same admin on/off setting would otherwise HTTP-400.
        bind_kwargs: dict = {"max_tokens": cmd.max_tokens, "temperature": _OPTIMIZE_TEMPERATURE}
        from app.adapters.llm.presets import PRESETS

        thinking_payload: dict | None = None
        if cmd.enable_thinking is False:
            # Off is universal — every preset we recognise uses
            # ``"disabled"``. Don't use the mapper; just hard-set.
            thinking_payload = {"type": "disabled"}
        elif cmd.enable_thinking is True:
            preset = PRESETS.get(cmd.preset_key or "")
            if preset is not None and preset.thinking_mode_for is not None:
                payload = preset.thinking_mode_for(True)
                thinking_payload = payload if payload is not None else None
            else:
                # No preset (CUSTOM / unset) or no mapper — degrade to the
                # historical GLM on-mode payload so existing call sites
                # that don't pass ``preset_key`` keep working.
                thinking_payload = {"type": "enabled"}
        # enable_thinking is None → no override; the chat model already has
        # the provider-config-level preset built in.

        if thinking_payload is not None:
            bind_kwargs["extra_body"] = {"thinking": thinking_payload}

        chain = self._chat_model.bind(**bind_kwargs)
        # Step 7 plumbing — mint a single trace id for the wire HTTP
        # call so the http-side log line (``llm-http.log``) and the
        # callback-side log line (``llm-calls.log``) join on it instead
        # of by time-window + URL. The same id is threaded via TWO
        # channels:
        #   1. ``metadata["craftink_http_trace_id"]`` — echoed onto the
        #      callback log line by ``LlmCallLogger.on_llm_start``.
        #   2. ``app.observability.llm_http_logger._HTTP_TRACE_ID_VAR`` —
        #      a contextvar active for the duration of the ``ainvoke``
        #      so the httpx event hook (``_on_request``) stamps the
        #      same id as ``craftink_run_id`` on the http log line.
        from app.observability.llm_http_logger import http_trace_id_scope

        http_trace_id = uuid.uuid4().hex
        try:
            # The LLM-call audit log is wired via the LangChain ``config``
            # channel (``callbacks`` + ``metadata``). We use the style
            # name as the business identifier because Optimize is invoked
            # once per style-detail "AI 优化" click — no TaskRun.run_id
            # flows in here. The deterministic stand-in
            # (``DeterministicChatModel``) does NOT route through the
            # LangChain callback plumbing, so its offline invocations
            # stay out of the audit log without an explicit allowlist
            # check.
            with http_trace_id_scope(http_trace_id):
                result = await chain.ainvoke(
                    messages,
                    config={
                        "callbacks": [LlmCallLogger.get()],
                        "metadata": {
                            "craftink_run_id": f"optimize:{cmd.style_name}",
                            "craftink_node_name": "optimize_style",
                            "craftink_http_trace_id": http_trace_id,
                        },
                    },
                )
        except (openai.APIError, httpx.HTTPError) as exc:
            pe = translate_llm_error(exc)
            raise ValidationError(
                "LLM provider failed to optimize style",
                details={"code": pe.code, "message": str(pe)},
            ) from exc
        except Exception as exc:  # noqa: BLE001 — content extraction / validation
            raise ValidationError(
                "LLM response could not be parsed into a style description",
                details={"error_type": type(exc).__name__, "message": str(exc)[:500]},
            ) from exc

        # The model returns a plain AIMessage — ``content`` is the LLM's
        # free-form style profile (natural language / Markdown). Carried
        # verbatim into ``raw``; no structured-output parsing.
        content = result.content if hasattr(result, "content") else str(result)
        if not isinstance(content, str) or not content.strip():
            raise ValidationError(
                "LLM returned an empty optimized style description",
                details={"content_type": type(content).__name__},
            )

        return StyleDescription(raw=content)


__all__ = [
    "OptimizeStyleCommand",
    "OptimizeStyleHandler",
    "StyleDescription",
]
