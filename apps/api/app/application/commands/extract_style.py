"""ExtractStyleCommand (US2 / FR-004).

Given a set of reference article texts (the materials the user already
imported into the knowledge base), ask an LLM to derive a writing-style
description.

**Pure computation — does NOT persist.** The route returns the description
to the caller; the caller persists it via `POST /v1/styles`. Persisting here
used to create a throwaway WritingStyle that, combined with the frontend's
own `createStyle` call, produced DUPLICATE style records (the dual-write
bug). The route docstring ("No persistence happens here") now matches the
code.

The handler invokes the chat model **directly** (no `with_structured_output`)
and carries the model's free-form reply verbatim into `StyleDescription.raw`.
The previous structured-output path (`response_format=json_schema` via
langchain) broke whenever an admin rewrote `prompt.extract_style.system`
to emit Markdown instead of the matching JSON shape — GLM honoured the
prompt and ignored the schema constraint, so the JSON parse died on the
Markdown (the extract_style 422 regression). Free-form text is the single
shape every downstream consumer (the drafter's system message) already
supported. Temperature stays locked at 0.3.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Sequence

import httpx
import openai
from langchain_core.language_models import BaseChatModel

from app.adapters.llm.error_translate import translate_llm_error
from app.domain.shared.errors import ValidationError
from app.domain.style.style import StyleDescription
from app.infrastructure.prompts.cache import cache as prompt_cache
from app.observability.llm_call_logger import LlmCallLogger


# Style-extraction system message — now sourced from the admin-editable
# prompt cache (``prompt.extract_style.system``). The function form
# preserves the old module-level constant call sites while making the
# lookup hot-pluggable. On cache miss (e.g. first boot before the
# lifespan hook ran, or a failed DB load) it falls back to the registry
# default — the writing pipeline NEVER crashes on a prompt miss.
def _system_prompt() -> str:
    return prompt_cache.get("prompt.extract_style.system")


@dataclass
class ExtractStyleCommand:
    name: str
    reference_texts: Sequence[str]
    user_hint: str = ""
    owner_id: uuid.UUID | None = None
    # Output token budget. The route passes the provider config's max_tokens
    # so reasoning models (which spend tokens on reasoning_content BEFORE
    # content) don't get truncated mid-thought.
    max_tokens: int = 2048
    # Tri-state thinking control, per-vendor via presets.thinking_mode_for:
    #   None   → use the chat model's default (set at build_chat_model
    #             construction from ``LlmProviderConfig.thinking_enabled``)
    #   True   → force the preset's "on" mode (GLM "enabled", MiniMax
    #             "adaptive", ...)
    #   False  → force ``{"type": "disabled"}`` (universal off)
    # ``preset_key`` is required to translate True/False into the wire
    # payload the vendor accepts; when absent, EnableThinking still works
    # but defaults to the legacy GLM "enabled" value for backward compat.
    enable_thinking: bool | None = None
    preset_key: str | None = None


class ExtractStyleHandler:
    def __init__(self, chat_model: BaseChatModel) -> None:
        self._llm = chat_model

    async def handle(self, cmd: ExtractStyleCommand) -> StyleDescription:
        """Derive a StyleDescription from reference texts via the LLM.

        No persistence — see module docstring. ``cmd.owner_id`` is accepted
        for command-shape compatibility but is NOT used here; it flows to the
        caller's subsequent `POST /v1/styles` instead.
        """
        if not cmd.reference_texts:
            raise ValidationError(
                "at least one reference article is required to extract a style",
                details={"reference_count": 0},
            )
        if not cmd.name or len(cmd.name) > 120:
            raise ValidationError(
                "name must be 1..120 chars",
                details={"length": len(cmd.name) if cmd.name else 0},
            )

        return await self._invoke_llm(cmd)

    async def _invoke_llm(self, cmd: ExtractStyleCommand) -> StyleDescription:
        """Call the chat model and carry its free-form reply into a
        StyleDescription (``raw``)."""
        from langchain_core.messages import HumanMessage, SystemMessage

        user_prompt_parts: list[str] = []
        if cmd.user_hint:
            user_prompt_parts.append(f"用户额外提示：{cmd.user_hint}")
        user_prompt_parts.append("以下是参考文章：\n")
        for idx, text in enumerate(cmd.reference_texts, start=1):
            snippet = text.strip()
            if len(snippet) > 4000:
                snippet = snippet[:4000] + "\n…（已截断）"
            user_prompt_parts.append(f"\n--- 参考文章 {idx} ---\n{snippet}\n")
        user_prompt = "\n".join(user_prompt_parts)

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
        bind_kwargs: dict = {"max_tokens": cmd.max_tokens, "temperature": 0.3}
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

        chain = self._llm.bind(**bind_kwargs)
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
            # channel (``callbacks`` + ``metadata``). We use ``cmd.name`` as
            # the business identifier because ExtractStyle is invoked once
            # per style-create request — no TaskRun.run_id flows in here.
            # The deterministic stand-in (``DeterministicChatModel``) does
            # NOT route through the LangChain callback plumbing, so its
            # offline invocations stay out of the audit log without an
            # explicit allowlist check.
            with http_trace_id_scope(http_trace_id):
                result = await chain.ainvoke(
                    messages,
                    config={
                        "callbacks": [LlmCallLogger.get()],
                        "metadata": {
                            "craftink_run_id": str(cmd.name),
                            "craftink_node_name": "extract_style",
                            "craftink_http_trace_id": http_trace_id,
                        },
                    },
                )
        except (openai.APIError, httpx.HTTPError) as exc:
            pe = translate_llm_error(exc)
            raise ValidationError(
                "LLM provider failed to extract style",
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
                "LLM returned an empty style description",
                details={"content_type": type(content).__name__},
            )

        return StyleDescription(raw=content)


__all__ = ["ExtractStyleCommand", "ExtractStyleHandler"]
