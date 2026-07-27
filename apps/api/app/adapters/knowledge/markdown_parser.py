"""Markdown parser for material import (T077 / US3).

Splits a Markdown string into `MaterialChunk` value objects suitable for
keyword search + embedding.

Strategy:
  1. Strip BOM + normalise line endings.
  2. Enforce max bytes limit (`markdown_max_bytes`).
  3. Split on H1 / H2 headings (`^# …` / `^## …`); each section keeps its
     heading text as a one-line prefix.
  4. Within a section, split on blank lines (paragraph boundary).
  5. Accumulate paragraphs into a chunk until projected token count exceeds
     `max_tokens_per_chunk`; then flush.
  6. Empty chunks are skipped.

Token estimation: `len(text) // 4`. This is a coarse heuristic that holds for
English/CJK prose; a real tokeniser arrives in US7 polish. The intent here is
to bound chunk size, not to count tokens exactly.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from app.core.settings import get_settings
from app.domain.knowledge.material import MaterialChunk
from app.domain.shared.errors import ValidationError


_HEADING_RE = re.compile(r"^(#{1,2})\s+(.*)$", re.MULTILINE)
_TOKEN_CHARS_PER_TOKEN = 4  # rough heuristic


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // _TOKEN_CHARS_PER_TOKEN)


def _normalise(text: str) -> str:
    if text.startswith("﻿"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


class MarkdownParser:
    """Section-aware Markdown → MaterialChunk list."""

    def __init__(self, *, max_bytes: int | None = None, max_tokens_per_chunk: int = 800) -> None:
        settings = get_settings()
        self._max_bytes = max_bytes if max_bytes is not None else settings.markdown_max_bytes
        self._max_tokens = max_tokens_per_chunk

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
            for content in self._pack_section(section, self._max_tokens):
                chunks.append(
                    MaterialChunk(
                        material_id=material_id or _zero_uuid(),
                        ordinal=ordinal,
                        content_md=content,
                        token_count=_estimate_tokens(content),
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

    def _pack_section(self, section: str, max_tokens: int) -> Iterable[str]:
        """Yield chunk-sized slices from a section."""
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", section) if p.strip()]
        if not paragraphs:
            return []
        out: list[str] = []
        buffer: list[str] = []
        buffer_tokens = 0
        for para in paragraphs:
            para_tokens = _estimate_tokens(para)
            # Single paragraph bigger than max → emit as its own chunk
            # (we never silently truncate — better to oversize a chunk than lose data).
            if para_tokens > max_tokens:
                if buffer:
                    out.append("\n\n".join(buffer))
                    buffer, buffer_tokens = [], 0
                out.append(para)
                continue
            if buffer_tokens + para_tokens > max_tokens and buffer:
                out.append("\n\n".join(buffer))
                buffer, buffer_tokens = [], 0
            buffer.append(para)
            buffer_tokens += para_tokens
        if buffer:
            out.append("\n\n".join(buffer))
        return out


def _zero_uuid():
    """Placeholder UUID used when caller does not provide a material_id yet.

    The repository overwrites this on persist via the FK; we just need *some*
    value so the dataclass default factory is satisfied. Returning a fresh
    uuid4 keeps us honest about not leaking between chunks.
    """
    import uuid

    return uuid.uuid4()