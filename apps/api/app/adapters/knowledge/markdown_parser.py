"""Markdown parser for material import (T077 / US3 / FR-005 + FR-008 polish).

Splits a Markdown string into ``MaterialChunk`` value objects suitable for
keyword search + embedding.

Pipeline:
  1. Strip BOM + normalise line endings.
  2. Enforce max bytes limit (``markdown_max_bytes``).
  3. Split on H1 / H2 headings (``^# …`` / ``^## …``); each section keeps its
     heading text as a one-line prefix.
  4. Within a section, split on blank lines (paragraph boundary).
  5. Accumulate paragraphs into a chunk until projected bge-m3 token count
     exceeds ``max_tokens_per_chunk``; then flush, carrying the last
     ``chunk_overlap`` tokens of the just-flushed chunk as the prefix of the
     next chunk so semantic context isn't lost at chunk boundaries.
  6. Empty chunks are skipped.

Token counting
--------------
The cap is enforced with **bge-m3 subword tokens** (``AutoTokenizer`` via
``adapters.knowledge.tokenizer``). We chose bge-m3 because the embedder in
Phase B will be bge-m3, so the chunk-size budget matches the input shape the
embedder actually sees. The pre-Phase-A heuristic was ``len // 4`` which
underestimated Chinese (CJK characters are often 1 token each, not 4 chars).
bge-m3's XLM-RoBERTa tokenizer handles both languages consistently.

Tests inject a fast counter (``lambda text: int``) via ``token_counter=`` to
avoid the ~5 MB tokenizer download in CI; production uses the real bge-m3
counter by default.

Overlap semantics
-----------------
After each flush the tail paragraphs (up to ``chunk_overlap`` bge-m3 tokens)
are recorded and prepended to the *next* chunk's buffer. This means chunk
boundaries are not hard cuts — the end of chunk N reappears at the start of
chunk N+1, which improves downstream retrieval recall (the reranker in
Phase C benefits from seeing context that straddles two chunks). The first
chunk never has a prefix; a single-paragraph chunk larger than the cap is
emitted verbatim (we never silently truncate).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from app.adapters.knowledge.tokenizer import TokenCounter, count_bge_m3_tokens
from app.core.settings import get_settings
from app.domain.knowledge.material import MaterialChunk
from app.domain.shared.errors import ValidationError


_HEADING_RE = re.compile(r"^(#{1,2})\s+(.*)$", re.MULTILINE)

# Sentence-end punctuation for sentence-level chunking/overlap (M7).
# CJK: 。！？；  ASCII: . ! ? ;  Captured so re.split keeps the delimiter.
_SENTENCE_CHARS = "。！？；.!?;"
_SENTENCE_END_RE = re.compile(f"([{_SENTENCE_CHARS}])")

# Default chunk cap dropped from 800 → 512 bge-m3 tokens (Phase A1, see
# docs/knowledge-base-rag-tech-selection.md §3.4). 512 keeps bge-m3 under its
# 8192-token native max with comfortable headroom and aligns with the
# ``max_position_embeddings`` of common reranker checkpoints.
DEFAULT_MAX_TOKENS_PER_CHUNK = 512

# Default overlap = 80 bge-m3 tokens (≈ 15 % of 512). Empirically bge-m3
# needs ≥ 50 tokens of context to form a useful dense vector for a chunk's
# leading sentence; 80 leaves headroom for a short Chinese paragraph.
DEFAULT_CHUNK_OVERLAP = 80

# Fallback heuristic used only when no tokenizer is available and no
# counter is injected. Production never hits this; tests use it before
# they wire a mock counter. ``len // 4`` mirrors the pre-A1 behaviour so
# the existing test corpus stays meaningful.
_TOKEN_CHARS_PER_TOKEN = 4


def _estimate_tokens_heuristic(text: str) -> int:
    return max(1, len(text) // _TOKEN_CHARS_PER_TOKEN)


def _normalise(text: str) -> str:
    if text.startswith("﻿"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


class MarkdownParser:
    """Section-aware Markdown → MaterialChunk list."""

    def __init__(
        self,
        *,
        max_bytes: int | None = None,
        max_tokens_per_chunk: int = DEFAULT_MAX_TOKENS_PER_CHUNK,
        chunk_overlap: int = DEFAULT_CHUNK_OVERLAP,
        token_counter: TokenCounter | None = None,
    ) -> None:
        if max_tokens_per_chunk <= 0:
            raise ValidationError("max_tokens_per_chunk must be > 0")
        if chunk_overlap < 0:
            raise ValidationError("chunk_overlap must be >= 0")
        # ``chunk_overlap >= max_tokens`` is degenerate (every chunk after
        # the first is almost entirely overlap) but we don't raise — the
        # algorithm still works, it just produces mostly-duplicate chunks.
        # Production config is overlap=80 vs max=512 so this can't happen
        # by accident.

        settings = get_settings()
        self._max_bytes = max_bytes if max_bytes is not None else settings.markdown_max_bytes
        self._max_tokens = max_tokens_per_chunk
        self._chunk_overlap = chunk_overlap
        self._token_counter: TokenCounter = token_counter or count_bge_m3_tokens

    def parse(self, markdown: str, *, material_id=None) -> list[MaterialChunk]:
        text = _normalise(markdown)
        if not text.strip():
            return []
        encoded_size = len(text.encode("utf-8"))
        if encoded_size > self._max_bytes:
            raise ValidationError(
                "markdown exceeds size limit",
                details={"size_bytes": encoded_size, "max_bytes": self._max_bytes},
            )

        chunks: list[MaterialChunk] = []
        sections = self._split_sections(text)
        ordinal = 0

        for section in sections:
            for content in self._pack_section(section):
                chunks.append(
                    MaterialChunk(
                        material_id=material_id or _zero_uuid(),
                        ordinal=ordinal,
                        content_md=content,
                        token_count=self._token_counter(content),
                    )
                )
                ordinal += 1
        return chunks

    # ------------------------------------------------------------------ helpers

    def _split_sections(self, text: str) -> list[str]:
        """Return list of section strings (each preserving its leading heading)."""
        indices = [(m.start(), m.end(), m.group(2).strip()) for m in _HEADING_RE.finditer(text)]
        if not indices:
            stripped = text.strip()
            return [stripped] if stripped else []
        sections: list[str] = []
        # Body before the first heading becomes an untitled section.
        if indices[0][0] > 0:
            prelude = text[: indices[0][0]].strip()
            if prelude:
                sections.append(prelude)
        for i, (start, end, heading) in enumerate(indices):
            body_start = end
            body_end = indices[i + 1][0] if i + 1 < len(indices) else len(text)
            body = text[body_start:body_end].strip()
            # Skip headings without body — produces zero-content chunks.
            if not body:
                continue
            section_text = f"## {heading}\n\n{body}".strip()
            if section_text.strip():
                sections.append(section_text)
        return sections

    def _pack_section(self, section: str) -> list[str]:
        """Yield chunk-sized slices from a section with sentence-level overlap.

        Algorithm (M7, 2026-08-03 — sentence-granular, supersedes the
        paragraph-granular Phase A1 version; plan A1/A2 asked for "jieba
        句号切" all along):
        - Split the section into paragraphs (blank-line separated), then
          each paragraph into **sentences** at CJK + ASCII end
          punctuation (``。！？；.!?;``). The unit stream is sentences
          interleaved with the paragraph-break marker so chunk content
          keeps paragraph structure without merging unrelated prose.
        - Walk units; accumulate into a buffer until adding the next
          sentence would push it past ``max_tokens``; then flush.
        - On flush, record the trailing **sentences** whose token count
          is ≤ ``chunk_overlap`` and prepend them to the next chunk —
          overlap now breaks at sentence boundaries, not paragraph
          boundaries, so a chunk never starts mid-sentence.
        - A single sentence larger than ``max_tokens`` is emitted verbatim
          (we never silently truncate). Its own flush resets the overlap
          prefix.
        - Paragraph-break markers never seed an overlap prefix, so a
          prefix never begins with a blank line.
        - This also closes the "oversized single paragraph" hole: a long
          paragraph with several sentence ends is now split across chunks
          at sentence boundaries instead of emitted as one giant chunk
          (the 2ceac830 chunk-4 = 548-token case).
        """
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", section) if p.strip()]
        if not paragraphs:
            return []

        # Build the sentence unit stream. The first sentence of each
        # paragraph after the first is prefixed with "\n\n" so joining
        # with "" reconstructs the original paragraph layout (and overlap
        # can strip the prefix to avoid starting a chunk with a blank line).
        units: list[str] = []
        for i, para in enumerate(paragraphs):
            sents = self._split_sentences(para) or [para]
            for j, s in enumerate(sents):
                units.append(("\n\n" + s) if (i > 0 and j == 0) else s)

        max_tokens = self._max_tokens
        overlap = self._chunk_overlap
        counter = self._token_counter

        out: list[str] = []
        buffer: list[str] = []
        buffer_tokens = 0
        # Trailing sentences from the previous flushed chunk, prepended to
        # the *next* emitted chunk. Reset when the flush source was an
        # oversized single sentence (no clean overlap boundary).
        overlap_prefix: list[str] = []

        def flush() -> None:
            nonlocal buffer, buffer_tokens, overlap_prefix
            if not buffer:
                return
            out.append("".join(buffer))
            overlap_prefix = _tail_units(buffer, overlap, counter)
            buffer = []
            buffer_tokens = 0

        for unit in units:
            unit_tokens = counter(unit)
            # Single sentence bigger than max → emit alone (strip any
            # paragraph-break prefix), reset overlap.
            if unit_tokens > max_tokens:
                flush()
                out.append(unit.lstrip("\n"))
                overlap_prefix = []
                continue
            # Adding this sentence would overflow → flush, then seed the
            # new buffer with the overlap prefix (trailing sentences of
            # the chunk just flushed).
            effective = buffer_tokens + unit_tokens + (
                sum(counter(p) for p in overlap_prefix) if overlap_prefix and not buffer else 0
            )
            if effective > max_tokens and buffer:
                flush()
            # Seed the new buffer with the overlap prefix when it is empty.
            if not buffer and overlap_prefix:
                buffer.extend(overlap_prefix)
                buffer_tokens = sum(counter(p) for p in overlap_prefix)
            buffer.append(unit)
            buffer_tokens += unit_tokens

        flush()
        return out

    @staticmethod
    def _split_sentences(text: str) -> list[str]:
        """Split ``text`` into sentences at CJK + ASCII end punctuation.

        Each returned sentence keeps its trailing punctuation and any
        leading whitespace, so re-joining with "" reconstructs the
        original spacing (English "A. B." stays spaced, CJK stays tight).
        Whitespace-only fragments are dropped. Text with no end
        punctuation returns ``[]`` so the caller falls back to the whole
        paragraph as one unit.
        """
        parts = _SENTENCE_END_RE.split(text)
        units: list[str] = []
        buf = ""
        for part in parts:
            buf += part
            # split() emits the captured delimiter as a separate element;
            # when ``part`` is a lone delimiter, ``buf`` ends a sentence.
            if len(part) == 1 and part in _SENTENCE_CHARS:
                if buf.strip():
                    units.append(buf)
                buf = ""
        if buf.strip():
            units.append(buf)
        return units


def _tail_units(buffer: list[str], overlap: int, counter: TokenCounter) -> list[str]:
    """Pick trailing **sentences** from ``buffer`` whose bge-m3 token sum
    is ≤ ``overlap``, returned in original order so the prefix reads
    naturally. Each sentence's leading paragraph-break is stripped so the
    overlap prefix never begins with a blank line. We always keep at least
    the last sentence even if it alone exceeds the budget: one sentence of
    context is better than an empty overlap.
    """
    if overlap == 0 or not buffer:
        return []
    tail: list[str] = []
    tail_tokens = 0
    for unit in reversed(buffer):
        clean = unit.lstrip("\n")
        ut = counter(clean)
        # Don't start a prefix we can't finish; once we have at least one
        # sentence, stop when adding another would overflow.
        if tail and tail_tokens + ut > overlap:
            break
        tail.insert(0, clean)
        tail_tokens += ut
        if tail_tokens >= overlap:
            break
    return tail


def _zero_uuid():
    """Placeholder UUID used when caller does not provide a material_id yet.

    The repository overwrites this on persist via the FK; we just need *some*
    value so the dataclass default factory is satisfied. Returning a fresh
    uuid4 keeps us honest about not leaking between chunks.
    """
    import uuid

    return uuid.uuid4()


# Re-export so callers (e.g. tests, ProjectParser) can pin a counter without
# importing the module under a different alias.
__all__ = [
    "DEFAULT_CHUNK_OVERLAP",
    "DEFAULT_MAX_TOKENS_PER_CHUNK",
    "MarkdownParser",
    "TokenCounter",
    "_estimate_tokens_heuristic",
]