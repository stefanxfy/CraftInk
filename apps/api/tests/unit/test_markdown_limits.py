"""Unit tests for MarkdownParser (T071 / US3 / FR-005).

Covers: empty input, only-title input, single section, multi-section,
forced split when paragraph exceeds max tokens, and the global size guard.
"""
from __future__ import annotations

import uuid

import pytest

from app.adapters.knowledge.markdown_parser import MarkdownParser
from app.domain.shared.errors import ValidationError


def _parser(max_tokens: int = 200, max_bytes: int | None = None) -> MarkdownParser:
    return MarkdownParser(max_bytes=max_bytes, max_tokens_per_chunk=max_tokens)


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
    chunks = _parser(max_tokens=800).parse(md)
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
    huge_para = "x" * 4_000  # ~1000 tokens, > max_tokens=200
    md = f"# Title\n\nSmall.\n\n{huge_para}\n\nTail."
    chunks = _parser(max_tokens=200).parse(md)
    # The huge paragraph is forced as its own chunk; small + tail may pack.
    contents = [c.content_md for c in chunks]
    assert any("x" * 4_000 in c for c in contents)
    # The oversized chunk is never silently truncated.
    assert any(len(c) >= 4_000 for c in contents)


def test_pack_threshold_forces_split_when_buffer_exceeds_max():
    paras = [f"Paragraph {i}." for i in range(40)]
    md = "# Title\n\n" + "\n\n".join(paras)
    chunks = _parser(max_tokens=80).parse(md)
    # With ~5 tokens per paragraph and max=80, expect multiple chunks.
    assert len(chunks) > 1
    # Ordinals continuous.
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
    # heuristic: ~ 5 chars per token → at least 1, at most len/4 rounded up
    assert chunks[0].token_count <= len(chunks[0].content_md)


def test_strips_bom():
    chunks = _parser().parse("﻿# Title\n\nBody.")
    assert len(chunks) == 1
    assert "Body" in chunks[0].content_md


def test_chunks_have_material_id_when_provided():
    material_id = uuid.uuid4()
    chunks = _parser().parse("Body.", material_id=material_id)
    assert chunks[0].material_id == material_id