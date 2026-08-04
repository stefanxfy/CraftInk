"""Multi-format binary doc converter using markitdown (Phase A4).

Wraps ``markitdown.MarkItDown`` so the import pipeline can route a
PDF through the same downstream ``MarkdownParser`` as a hand-written
``.md`` file: ``bytes → text → MarkdownParser.parse → MaterialChunks``.

Why this lives behind a thin wrapper
------------------------------------
The interesting work — token budgeting, overlap, heading-aware chunking
— is in ``MarkdownParser``. We don't want to duplicate any of it just
because the input format is PDF. So this module does only the format
conversion and hands the markdown string off unchanged.

What we support today
---------------------
Only PDF (``markitdown[pdf]`` extra). Adding DOCX / PPTX means
installing ``markitdown[docx,pptx]`` and adding the extension to
``SUPPORTED_EXTENSIONS`` — no logic change.

What we deliberately don't support yet
--------------------------------------
- **PDF images.** markitdown's PDF path (pdfminer.six) is text-only.
  Adding image extraction is A4.5 polish (would need pymupdf +
  S3 upload + URL injection). See
  ``docs/knowledge-base-rag-tech-selection.md`` §3.6.
- **OCR.** Image-only PDFs (scans) return empty text from markitdown.
  Same polish window — would need a Tesseract / Azure OCR sidecar.

Failure mode
------------
``convert`` raises ``UnsupportedFormatError`` for unknown extensions
and ``ValidationError`` for oversize input. ``markitdown``'s own
parse errors propagate as-is — the import handler translates them
into a ``Material.mark_failed`` with the original exception's text.
"""
from __future__ import annotations

import io
from typing import Any, ClassVar, Protocol

from app.core.settings import get_settings
from app.domain.shared.errors import ValidationError


class UnsupportedFormatError(ValidationError):
    """Raised when the caller asks for a format we don't have a
    converter for. ``ImportMaterialHandler`` catches this and routes
    the file to ``MarkdownParser`` / ``TreeSitterParser`` instead."""


class _ConverterLike(Protocol):
    """Minimal interface we need from a markitdown-compatible converter.

    Defined here so tests can inject a mock without pulling in the
    full ``markitdown.MarkItDown`` surface (which includes many
    optional converters we don't use).
    """

    def convert_stream(
        self,
        stream: io.BufferedIOBase,
        *,
        file_extension: str | None = None,
        **kwargs: Any,
    ) -> Any: ...


class MarkitdownParser:
    """Binary doc → Markdown text converter (PDF only at A4).

    One instance is safe to share across requests; ``MarkItDown()``
    is thread-safe and stateless.
    """

    SUPPORTED_EXTENSIONS: ClassVar[frozenset[str]] = frozenset({".pdf"})

    def __init__(
        self,
        *,
        max_bytes: int | None = None,
        converter: _ConverterLike | None = None,
    ) -> None:
        settings = get_settings()
        self._max_bytes = (
            max_bytes if max_bytes is not None else settings.markdown_max_bytes
        )
        # Default to the real markitdown converter; tests inject a mock.
        # We don't eagerly instantiate MarkItDown so a process that
        # imports this module but never imports a PDF doesn't pay for
        # the converter registry scan.
        self._converter: _ConverterLike | None = converter

    def supports(self, file_ext: str) -> bool:
        return file_ext.lower() in self.SUPPORTED_EXTENSIONS

    def convert(self, file_bytes: bytes, file_ext: str) -> str:
        """Convert ``file_bytes`` (a binary document of kind ``file_ext``)
        to a Markdown string suitable for ``MarkdownParser.parse``.

        Returns an empty string for empty input (rather than raising)
        so the import handler can record a zero-chunk import — useful
        for telemetry even when the doc was a blank page.
        """
        ext = file_ext.lower()
        if not self.supports(ext):
            raise UnsupportedFormatError(
                f"markitdown parser does not support {file_ext!r}",
                details={"supported": sorted(self.SUPPORTED_EXTENSIONS)},
            )
        if len(file_bytes) > self._max_bytes:
            raise ValidationError(
                "file exceeds size limit",
                details={
                    "size_bytes": len(file_bytes),
                    "max_bytes": self._max_bytes,
                },
            )
        if not file_bytes:
            return ""

        converter = self._ensure_converter()
        result = converter.convert_stream(io.BytesIO(file_bytes), file_extension=ext)
        return getattr(result, "text_content", "") or ""

    # -------------------------------------------------------------- helpers

    def _ensure_converter(self) -> _ConverterLike:
        if self._converter is not None:
            return self._converter
        from markitdown import MarkItDown  # local import: keep import light

        self._converter = MarkItDown()
        return self._converter


__all__ = ["MarkitdownParser", "UnsupportedFormatError"]