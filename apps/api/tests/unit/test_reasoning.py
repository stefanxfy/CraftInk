"""Unit tests for ``app.adapters.llm.reasoning`` (ProviderAdapter normalization).

Pins the Phase-1 contract:
  * ``ThinkTagExtractor`` relocates a closed ``<think>…</think>`` block from
    ``content`` to ``additional_kwargs["reasoning_content"]``, in place;
  * idempotent; no-op without ``<think>``; merges multiple blocks;
  * leaves unclosed ``<think>`` and non-string (multimodal) content alone;
  * ``get_adapter`` maps known presets and falls back to DEFAULT for
    unknown / None.
"""
from __future__ import annotations

from langchain_core.messages import AIMessage

from app.adapters.llm.reasoning import (
    ADAPTERS,
    DEFAULT_ADAPTER,
    REASONING_KEY,
    ThinkTagExtractor,
    get_adapter,
)


def _ai(content, **kwargs):
    return AIMessage(content=content, **kwargs)


class TestThinkTagExtractor:
    def test_extracts_and_strips_closed_think_block(self):
        ai = _ai("<think>let me plan</think>\n\n正文")
        out = ThinkTagExtractor().extract(ai)
        assert out is ai  # in-place mutation
        assert "<think>" not in out.content
        assert out.content == "正文"
        assert out.additional_kwargs[REASONING_KEY] == "let me plan"

    def test_preserves_surrounding_content(self):
        ai = _ai("<think>x</think>keep this")
        ThinkTagExtractor().extract(ai)
        assert ai.content == "keep this"

    def test_no_think_is_noop(self):
        ai = _ai("plain text")
        ThinkTagExtractor().extract(ai)
        assert ai.content == "plain text"
        assert REASONING_KEY not in ai.additional_kwargs

    def test_idempotent(self):
        ai = _ai("<think>once</think>body")
        extractor = ThinkTagExtractor()
        extractor.extract(ai)
        before = (ai.content, ai.additional_kwargs.get(REASONING_KEY))
        extractor.extract(ai)  # second run on already-normalized content
        after = (ai.content, ai.additional_kwargs.get(REASONING_KEY))
        assert before == after
        assert "<think>" not in ai.content

    def test_multiple_blocks_merged_into_one_reasoning(self):
        ai = _ai("<think>a</think>X<think>b</think>")
        ThinkTagExtractor().extract(ai)
        assert ai.content == "X"
        assert ai.additional_kwargs[REASONING_KEY] == "a\n\nb"

    def test_unclosed_think_left_untouched(self):
        # Phase-1 only closes closed blocks; unclosed is deferred.
        ai = _ai("<think>no closing tag here")
        ThinkTagExtractor().extract(ai)
        assert ai.content == "<think>no closing tag here"
        assert REASONING_KEY not in ai.additional_kwargs

    def test_non_string_content_is_noop(self):
        # Multimodal content (list of blocks) is not touched.
        ai = _ai([{"type": "text", "text": "<think>x</think>"}])
        ThinkTagExtractor().extract(ai)
        assert isinstance(ai.content, list)
        assert REASONING_KEY not in ai.additional_kwargs

    def test_case_insensitive_tag(self):
        ai = _ai("<THINK>plan</THINK>answer")
        ThinkTagExtractor().extract(ai)
        assert ai.content == "answer"
        assert ai.additional_kwargs[REASONING_KEY] == "plan"


class TestGetAdapter:
    def test_known_presets_resolve_to_registry(self):
        assert get_adapter("MINIMAX") is ADAPTERS["MINIMAX"]
        assert get_adapter("GLM") is ADAPTERS["GLM"]
        assert get_adapter("CUSTOM") is ADAPTERS["CUSTOM"]

    def test_unknown_preset_falls_back_to_default(self):
        assert get_adapter("UNKNOWN_VENDOR") is DEFAULT_ADAPTER

    def test_none_falls_back_to_default(self):
        assert get_adapter(None) is DEFAULT_ADAPTER

    def test_empty_string_falls_back_to_default(self):
        assert get_adapter("") is DEFAULT_ADAPTER


class TestNormalizeIntegration:
    def test_minimax_normalize_moves_think_to_additional_kwargs(self):
        ai = _ai("<think>plan</think>answer")
        out = get_adapter("MINIMAX").normalize(ai)
        assert out.content == "answer"
        assert out.additional_kwargs[REASONING_KEY] == "plan"

    def test_glm_normalize_is_noop_on_clean_content(self):
        # GLM reasoning already lives on the canonical key; content is clean.
        ai = _ai(
            "clean answer",
            additional_kwargs={REASONING_KEY: "glm reasoning"},
        )
        out = get_adapter("GLM").normalize(ai)
        assert out.content == "clean answer"
        assert out.additional_kwargs[REASONING_KEY] == "glm reasoning"

    def test_default_adapter_strips_think_for_unknown_vendor(self):
        ai = _ai("<think>x</think>body")
        out = get_adapter("SOME_NEW_VENDOR").normalize(ai)
        assert out.content == "body"
        assert out.additional_kwargs[REASONING_KEY] == "x"
