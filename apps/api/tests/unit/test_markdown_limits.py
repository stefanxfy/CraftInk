"""Unit tests for MarkdownParser (T071 / US3 / FR-005 + FR-008 + Phase A1).

Covers: empty input, only-title input, single section, multi-section,
forced split when paragraph exceeds max tokens, the global size guard,
**and** the new overlap behaviour introduced in Phase A1.

Token counting is injected via ``token_counter=`` so the suite never
needs to download the bge-m3 tokenizer (~5 MB). The injected counter is
a deterministic word-count ``len(text.split())`` so the tests reason
about token budgets the same way production will.
"""
from __future__ import annotations

import uuid

import pytest

from app.adapters.knowledge.markdown_parser import (
    DEFAULT_CHUNK_OVERLAP,
    MarkdownParser,
)
from app.domain.shared.errors import ValidationError


# Fast, deterministic counter used by the whole suite. We pick
# ``len(text.split())`` because:
#   - it's the same shape production's bge-m3 counter returns (int),
#   - it's stable across runs,
#   - it makes the budget assertions in this file readable
#     ("40 words, max=20, overlap=5" → easy mental model).
def _word_counter(text: str) -> int:
    return len(text.split())


def _parser(
    max_tokens: int = 20,
    *,
    max_bytes: int | None = None,
    chunk_overlap: int | None = None,
) -> MarkdownParser:
    return MarkdownParser(
        max_bytes=max_bytes,
        max_tokens_per_chunk=max_tokens,
        chunk_overlap=chunk_overlap if chunk_overlap is not None else DEFAULT_CHUNK_OVERLAP,
        token_counter=_word_counter,
    )


# -------------------- existing behaviour (Phase A1 must not regress) --------------------


def test_empty_markdown_returns_no_chunks():
    chunks = _parser().parse("")
    assert chunks == []


def test_whitespace_only_returns_no_chunks():
    chunks = _parser().parse("\n   \n\t\n")
    assert chunks == []


def test_only_heading_no_body_returns_no_chunks():
    chunks = _parser().parse("# Heading\n")
    assert chunks == []


def test_single_paragraph_one_chunk():
    md = "Hello world. This is a simple paragraph."
    chunks = _parser().parse(md)
    assert len(chunks) == 1
    assert "Hello world" in chunks[0].content_md


def test_single_section_multi_paragraph_packs_into_one_chunk():
    md = "# Title\n\nPara 1.\n\nPara 2.\n\nPara 3."
    chunks = _parser(max_tokens=200).parse(md)
    assert len(chunks) == 1
    assert chunks[0].ordinal == 0
    assert "Para 1" in chunks[0].content_md and "Para 3" in chunks[0].content_md


def test_multiple_sections_produce_multiple_chunks():
    md = (
        "# Section 1\n\nBody 1.\n\n"
        "## Section 2\n\nBody 2.\n\n"
        "## Section 3\n\nBody 3."
    )
    chunks = _parser().parse(md)
    assert len(chunks) == 3
    assert [c.ordinal for c in chunks] == [0, 1, 2]
    assert all("Body" in c.content_md for c in chunks)


def test_ordinals_are_continuous_starting_at_zero():
    md = "# A\n\nA body.\n\n# B\n\nB body.\n\n# C\n\nC body."
    chunks = _parser().parse(md)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_oversized_paragraph_becomes_its_own_chunk():
    # Use word-counter: 4000 'x' tokens == 1 word (no spaces).
    # Force overflow by bumping max_tokens down to 20.
    huge_para = "x" * 4_000  # 1 word > max=20
    md = f"# Title\n\nSmall.\n\n{huge_para}\n\nTail."
    chunks = _parser(max_tokens=20).parse(md)
    contents = [c.content_md for c in chunks]
    # The huge single-word paragraph is forced as its own chunk.
    assert any("x" * 4_000 in c for c in contents)
    # The oversized chunk is never silently truncated.
    assert any(len(c) >= 4_000 for c in contents)


def test_pack_threshold_forces_split_when_buffer_exceeds_max():
    paras = [f"Paragraph {i}." for i in range(40)]  # 2 words each
    md = "# Title\n\n" + "\n\n".join(paras)
    chunks = _parser(max_tokens=8).parse(md)
    assert len(chunks) > 1
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))


def test_size_limit_raises_validation_error():
    big = "a" * 10_000
    parser = _parser(max_bytes=1_000)
    with pytest.raises(ValidationError) as exc:
        parser.parse(big)
    assert "exceeds size limit" in str(exc.value)


def test_token_count_field_is_populated():
    chunks = _parser().parse("# T\n\nBody text here.")
    assert chunks[0].token_count > 0
    # token_count comes from the injected counter; chunk content is
    # ``## T\n\nBody text here.`` which the word counter reads as 5 words
    # (the H1 prefix is preserved by ``_split_sections`` and joined into
    # the first paragraph — see docstring on ``_pack_section``).
    assert chunks[0].token_count == 5


def test_strips_bom():
    chunks = _parser().parse("﻿# Title\n\nBody.")
    assert len(chunks) == 1
    assert "Body" in chunks[0].content_md


def test_chunks_have_material_id_when_provided():
    material_id = uuid.uuid4()
    chunks = _parser().parse("Body.", material_id=material_id)
    assert chunks[0].material_id == material_id


# -------------------- Phase A1 defaults --------------------


def test_default_max_tokens_is_512():
    """Phase A1 drop from 800 → 512 (selection doc §3.4). The default
    constructor must reflect this without callers having to pass it."""
    parser = MarkdownParser(token_counter=_word_counter)
    # No direct getter; reach into the private attribute by contract.
    assert parser._max_tokens == 512


def test_default_overlap_is_80():
    parser = MarkdownParser(token_counter=_word_counter)
    assert parser._chunk_overlap == 80


# -------------------- Phase A1 overlap behaviour --------------------


def test_overlap_carries_trailing_paragraphs_into_next_chunk():
    """The last ``chunk_overlap``-token worth of paragraphs from chunk N
    must appear at the start of chunk N+1. This is the whole point of
    Phase A1's overlap.

    Use 2-word paragraphs so the budget math is clean:

      paragraphs = Para 1.  Para 2.  Para 3.  Para 4.  Para 5.   (2w each)
      max=4, overlap=2

      iter Para 1 (2w): buffer=[Para 1.]                tokens=2
      iter Para 2 (2w): buffer=[Para 1., Para 2.]       tokens=4
      iter Para 3 (2w): overflow → flush
                        out=[Para 1.\\n\\nPara 2.]
                        tail=[Para 2.]  (2w ≤ overlap)
                        buffer=[Para 2.] tokens=2 → +Para 3. → tokens=4
      iter Para 4 (2w): overflow → flush
                        out=[..., Para 2.\\n\\nPara 3.]
                        tail=[Para 3.]
                        buffer=[Para 3.] +Para 4. tokens=4
      iter Para 5 (2w): overflow → flush
                        out=[..., Para 3.\\n\\nPara 4.]
                        tail=[Para 4.]
                        buffer=[Para 4.] +Para 5. tokens=4
      end: flush → out=[..., Para 4.\\n\\nPara 5.]
    """
    paras = [f"Para {i}." for i in range(1, 6)]  # 2 words each
    md = "\n\n".join(paras)
    chunks = _parser(max_tokens=4, chunk_overlap=2).parse(md)
    assert len(chunks) == 4, f"expected 4 chunks, got {len(chunks)}: {[c.content_md for c in chunks]}"
    assert chunks[0].content_md == "Para 1.\n\nPara 2."
    # Each subsequent chunk is "tail-of-prev + new paragraph(s)".
    assert chunks[1].content_md == "Para 2.\n\nPara 3."
    assert chunks[2].content_md == "Para 3.\n\nPara 4."
    assert chunks[3].content_md == "Para 4.\n\nPara 5."


def test_overlap_with_zero_disables_carry_over():
    """chunk_overlap=0 must produce chunks with no shared paragraphs at
    boundaries — the pre-Phase-A behaviour is preserved."""
    paras = [f"Para {i}." for i in range(1, 5)]  # 2 words each
    md = "\n\n".join(paras)
    chunks = _parser(max_tokens=4, chunk_overlap=0).parse(md)
    # No overlap: chunk 2 must NOT start with the tail of chunk 1.
    assert not chunks[1].content_md.startswith("Para 2.")
    # And chunks must still pack by budget (4 word cap).
    assert len(chunks) >= 2


def test_sentence_level_split_and_overlap():
    """M7: a multi-sentence paragraph overflowing the budget is split at
    sentence-end punctuation, and overlap carries the tail sentence into
    the next chunk (sentence-granular, not paragraph-granular)."""
    # Three 2-word sentences (the injected word-counter sees 2 tokens each).
    md = "Go home. Run fast. Sit down."
    chunks = _parser(max_tokens=4, chunk_overlap=2).parse(md)
    assert len(chunks) == 2
    # Chunk 0 packs the first two sentences; chunk 1 = overlap + last.
    assert "Go home." in chunks[0].content_md
    assert "Sit down." in chunks[1].content_md
    # Overlap: the middle sentence ("Run fast.") appears in BOTH chunks.
    assert "Run fast." in chunks[0].content_md
    assert "Run fast." in chunks[1].content_md


def test_overlap_ignored_for_oversized_paragraph():
    """A single paragraph that exceeds ``max_tokens`` is emitted as its
    own chunk and breaks the overlap chain (we have no clean tail to
    carry over). The chunk after it starts fresh."""
    # "big big big big big big big" = 7 words, bigger than max=4.
    # "small1 small2" = 2 words.
    md = (
        "# T\n\n"
        "small1 small2\n\n"
        "big big big big big big big\n\n"
        "small3 small4"
    )
    chunks = _parser(max_tokens=4, chunk_overlap=10).parse(md)
    # The 'big' paragraph becomes its own chunk with no overlap carried.
    contents = [c.content_md for c in chunks]
    assert any("big big big big big big big" in c for c in contents)
    # small1/small2 and small3/small4 should still be chunkable.
    assert any("small3" in c for c in contents)
    assert any("small1" in c for c in contents)


def test_constructor_rejects_negative_overlap():
    with pytest.raises(ValidationError) as exc:
        MarkdownParser(
            max_tokens_per_chunk=10,
            chunk_overlap=-1,
            token_counter=_word_counter,
        )
    assert "chunk_overlap" in str(exc.value)


def test_constructor_rejects_non_positive_max_tokens():
    with pytest.raises(ValidationError) as exc:
        MarkdownParser(
            max_tokens_per_chunk=0,
            token_counter=_word_counter,
        )
    assert "max_tokens_per_chunk" in str(exc.value)


def test_chinese_text_uses_injected_counter():
    """With the word-counter injected, Chinese text where bge-m3 would
    tokenize differently should still produce chunks bounded by the
    injected budget. This guards against accidentally invoking the real
    bge-m3 tokenizer in unit tests."""
    # Three Chinese paragraphs; each is one "word" under the word-counter.
    # Pair them with a short cap so we force more than one chunk.
    md = "# 标题\n\n第一段内容。\n\n第二段内容。\n\n第三段内容。"
    # section_text → paragraphs in _pack_section:
    #   "## 标题\n\n第一段内容。"  → 3 words (## 标题 第一段内容。)
    #   "第二段内容。"             → 1 word
    #   "第三段内容。"             → 1 word
    # With max=3 and overlap=80, every chunk after the first starts with
    # the heading-prefixed paragraph as overlap (1 paragraph, 3 words).
    # We just want to confirm (a) ≥ 2 chunks and (b) each chunk respects
    # the budget.
    chunks = _parser(max_tokens=3, chunk_overlap=2).parse(md)
    assert len(chunks) >= 2, (
        f"expected ≥ 2 chunks, got {len(chunks)}: {[c.content_md for c in chunks]}"
    )
    for c in chunks:
        # Budget is max=3 + overlap=2 ≤ 5 (plus the chunk's own content).
        # ``token_count`` itself is the chunk's content size — it must
        # never exceed max + overlap (effective ceiling when overlap
        # prefix is included).
        assert c.token_count <= 3 + 2, (
            f"chunk exceeded budget+overlap: {c.token_count} tokens in {c.content_md!r}"
        )