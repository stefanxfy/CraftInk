"""Provider-specific reasoning normalization (US5 follow-up — MiniMax leak fix).

Different LLM providers stash the model's chain-of-thought in different
places on the returned ``AIMessage``:

  - **MiniMax** embeds it inside ``content`` wrapped in ``<think>…</think>``;
  - **GLM** returns it in ``additional_kwargs["reasoning_content"]``.

``langchain_openai``'s ``_convert_message_to_dict``
(``.venv/.../langchain_openai/chat_models/base.py:387-466``) is a
**whitelist serializer** — it sends ``content`` / ``tool_calls`` /
``function_call`` / ``audio`` / ``name`` and **never** arbitrary
``additional_kwargs``. So GLM's reasoning is naturally never re-fed, but
**MiniMax's think lives in ``content`` and IS re-fed to the LLM**, where it
accumulates across reflection rounds (verified against
``var/log/llm-http.log``: every prior-turn assistant ``content`` in rounds
2-5 begins with ``<think>``, and round 5 returned HTTP 400 from the
accumulated length).

This module relocates reasoning out of ``content`` into the canonical
``additional_kwargs["reasoning_content"]`` key (the same key langchain's
own ``_extract_reasoning_from_additional_kwargs`` reads). It does three
things at once:

  1. ``content`` is cleaned → no longer re-fed to the LLM;
  2. ``additional_kwargs`` is never serialized onto the wire by the
     whitelist serializer → also never re-fed;
  3. one canonical fetch point: downstream reads
     ``additional_kwargs["reasoning_content"]`` regardless of provider.

Design
------
  - ``ReasoningExtractor``: a pluggable feature extractor that mutates the
    ``AIMessage`` in place and is idempotent. "Future reasoning may carry
    other markers, not just ``<think>``" — a new provider with a new marker
    only adds an extractor; ``invoke_structured`` never changes.
  - ``ProviderAdapter.normalize(ai)``: runs its extractors in order.
  - ``get_adapter(preset_key)``: resolves the adapter from the provider
    preset; unknown / ``None`` → ``DEFAULT_ADAPTER``.

Boundaries (intentional, documented so they don't read as gaps)
---------------------------------------------------------------
  - Phase-1 ships only ``ThinkTagExtractor`` (the sole observed leak) and
    only matches *closed* ``<think>…</think>`` blocks (DOTALL). Unclosed
    ``<think>`` is left for a later phase.
  - We do NOT reuse ``redaction._COT_PATTERNS``. The two lists have
    different semantics: redaction is a *lossy strip of arbitrary CoT
    markers* on free-form reflection text before persistence; normalization
    is a *relocation of identifiable reasoning* on a tool-call
    ``AIMessage.content``. Markers like stray ``<|…|>`` tokens or fenced
    tool blocks are not relocatable reasoning — moving them into
    ``reasoning_content`` would corrupt it, and coupling the layers would
    let a redaction change silently alter wire behaviour. ``redaction.py``
    is therefore untouched (FR-025 persistence/event boundary preserved).
  - GLM needs no dedicated extractor: its reasoning already sits on the
    canonical key and its ``content`` is already clean, so
    ``ThinkTagExtractor`` is a legitimate no-op on it. We do not build an
    ``AdditionalKwargsExtractor`` (no speculative no-ops).
  - ``extract_style.py`` (plain ``ainvoke``) is a known uncovered path:
    it returns an ``AIMessage`` but never feeds it into the messages
    channel, so there is nothing to redact — deferred to the
    reasoning-display phase.
  - ``AIMessage`` is mutable (``BaseMessage.model_config =
    ConfigDict(extra="allow")``, no ``frozen``, no ``validate_assignment``),
    so in-place mutation of ``content`` / ``additional_kwargs`` is safe and
    avoids fragile copies of ``tool_calls`` / ``usage_metadata`` /
    ``_craftink_elapsed_ms``.
  - Non-streaming: ``invoke_structured`` uses ``bound.ainvoke``. If real
    token streaming is introduced later, the extractor model needs a
    chunk-aware variant.
"""
from __future__ import annotations

import re
from typing import Protocol

from langchain_core.messages import AIMessage


# Canonical additional_kwargs key for reasoning. Matches the key langchain's
# own ``_extract_reasoning_from_additional_kwargs`` reads (Ollama/DeepSeek/GLM
# family) — i.e. the standard landing spot, not an invention.
REASONING_KEY = "reasoning_content"


class ReasoningExtractor(Protocol):
    """Relocate reasoning from ``content`` to ``additional_kwargs``, in place.

    Contract:
      * mutates the passed ``AIMessage`` (``content`` stripped of the
        reasoning marker, ``additional_kwargs[REASONING_KEY]`` overwritten
        with the extracted text);
      * **idempotent** — running it again on an already-normalized message
        is a no-op;
      * returns the same ``AIMessage`` object (for fluent call sites).
    """

    name: str

    def extract(self, ai: AIMessage) -> AIMessage:  # pragma: no cover - protocol
        ...


class ThinkTagExtractor:
    """Extract MiniMax-style ``<think>…</think>`` blocks.

    Removes every *closed* ``<think>…</think>`` block (DOTALL, so it spans
    newlines) from ``content``, joins their inner text, and writes it to
    ``additional_kwargs[REASONING_KEY]`` (overwrite). A no-op when
    ``content`` has no ``<think>``. Unclosed ``<think>`` is left untouched
    (Phase-1 closes closed blocks only).
    """

    name = "think_tag"
    _PATTERN = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
    _TAG_PATTERN = re.compile(r"</?think>", re.IGNORECASE)

    def extract(self, ai: AIMessage) -> AIMessage:
        content = ai.content
        if not isinstance(content, str) or "<think>" not in content.lower():
            return ai
        matches = self._PATTERN.findall(content)
        if not matches:
            return ai
        reasoning_parts = [
            self._TAG_PATTERN.sub("", block).strip() for block in matches
        ]
        reasoning = "\n\n".join(part for part in reasoning_parts if part)
        ai.content = self._PATTERN.sub("", content).strip()
        if reasoning:
            ai.additional_kwargs[REASONING_KEY] = reasoning
        return ai


class ProviderAdapter(Protocol):
    """Normalize a provider's raw ``AIMessage`` into the canonical shape:
    clean ``content`` + reasoning under ``additional_kwargs[REASONING_KEY]``.
    """

    def normalize(self, ai: AIMessage) -> AIMessage:  # pragma: no cover - protocol
        ...


class DefaultAdapter:
    """Run a fixed list of extractors in order; later extractors overwrite
    ``additional_kwargs[REASONING_KEY]`` (Phase-1 has a single extractor, so
    no ordering concern yet)."""

    def __init__(self, extractors: list[ReasoningExtractor]) -> None:
        self._extractors = extractors

    def normalize(self, ai: AIMessage) -> AIMessage:
        for extractor in self._extractors:
            extractor.extract(ai)
        return ai


# Shared singleton — extractors are stateless, so one instance serves every
# adapter entry below.
_THINK_EXTRACTOR = ThinkTagExtractor()

# Keyed by preset_key. Phase-1 entries are behaviourally identical (all just
# strip <think>); the dict shape is preserved so a future Phase-2 can swap a
# single entry to a vendor-specific extractor list without touching call sites.
ADAPTERS: dict[str, ProviderAdapter] = {
    "MINIMAX": DefaultAdapter([_THINK_EXTRACTOR]),
    "GLM": DefaultAdapter([_THINK_EXTRACTOR]),  # no-op on GLM's clean content
    "CUSTOM": DefaultAdapter([_THINK_EXTRACTOR]),
}

DEFAULT_ADAPTER: ProviderAdapter = DefaultAdapter([_THINK_EXTRACTOR])


def get_adapter(preset_key: str | None) -> ProviderAdapter:
    """Resolve the adapter for a provider preset.

    Unknown preset keys and ``None`` (no preset / CUSTOM with a blank key)
    fall back to ``DEFAULT_ADAPTER`` — a defensive ``<think>`` strip that is
    harmless on providers that never embed reasoning in ``content``.
    """
    if not preset_key:
        return DEFAULT_ADAPTER
    return ADAPTERS.get(preset_key, DEFAULT_ADAPTER)


__all__ = [
    "REASONING_KEY",
    "ReasoningExtractor",
    "ThinkTagExtractor",
    "ProviderAdapter",
    "DefaultAdapter",
    "ADAPTERS",
    "DEFAULT_ADAPTER",
    "get_adapter",
]
