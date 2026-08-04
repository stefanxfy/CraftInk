"""Unit tests for MarkitdownParser (Phase A4).

Most tests inject a fake converter so we never need real PDF bytes on
CI. One end-to-end test generates a real PDF via reportlab and verifies
the full markitdown round-trip — this is the canary that catches
markitdown API drift between versions.
"""
from __future__ import annotations

import io
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.adapters.knowledge.markitdown_parser import (
    MarkitdownParser,
    UnsupportedFormatError,
)
from app.domain.shared.errors import ValidationError


# --------------------------------------------------------------------------
# Fixtures


class _FakeResult:
    def __init__(self, text: str) -> None:
        self.text_content = text


class _FakeConverter:
    """In-memory stand-in for ``markitdown.MarkItDown``.

    Records each ``convert_stream`` call so tests can assert on
    extensions / byte payloads without touching the disk.
    """

    def __init__(self, *, result_text: str = "stub text", raise_exc: Exception | None = None) -> None:
        self.result_text = result_text
        self.raise_exc = raise_exc
        self.calls: list[dict[str, Any]] = []

    def convert_stream(
        self,
        stream: io.BufferedIOBase,
        *,
        file_extension: str | None = None,
        **kwargs: Any,
    ) -> _FakeResult:
        self.calls.append({
            "bytes": stream.read(),
            "file_extension": file_extension,
            "kwargs": kwargs,
        })
        if self.raise_exc is not None:
            raise self.raise_exc
        return _FakeResult(self.result_text)


def _parser(
    converter: _FakeConverter | None = None,
    *,
    max_bytes: int | None = None,
) -> MarkitdownParser:
    return MarkitdownParser(
        max_bytes=max_bytes,
        converter=converter,
    )


def _real_pdf_bytes(text: str = "Hello PDF World") -> bytes:
    """Generate a one-page PDF with ``text`` on it, via reportlab.

    Kept inline so the test file is self-contained (no fixture files
    to ship). Only used by the end-to-end test; the rest of the suite
    uses the fake converter."""
    from reportlab.pdfgen import canvas  # local import: reportlab is dev-only

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, text)
    c.showPage()
    c.save()
    return buf.getvalue()


# --------------------------------------------------------------------------
# Extension support


def test_supports_returns_true_for_pdf():
    assert _parser().supports(".pdf") is True


def test_supports_returns_true_for_uppercase_pdf():
    assert _parser().supports(".PDF") is True


def test_supports_returns_false_for_unknown_extension():
    p = _parser()
    assert p.supports(".docx") is False
    assert p.supports(".pptx") is False
    assert p.supports(".txt") is False
    assert p.supports(".md") is False


def test_supported_extensions_table_is_frozen():
    """Guards against accidentally adding unsupported formats without
    installing the matching markitdown extra."""
    p = _parser()
    assert isinstance(p.SUPPORTED_EXTENSIONS, frozenset)
    assert ".pdf" in p.SUPPORTED_EXTENSIONS


# --------------------------------------------------------------------------
# convert — happy path


def test_convert_returns_markdown_text():
    fake = _FakeConverter(result_text="# Title\n\nBody.")
    out = _parser(fake).convert(b"%PDF-1.4 fake bytes", ".pdf")
    assert out == "# Title\n\nBody."


def test_convert_handles_uppercase_extension():
    fake = _FakeConverter(result_text="ok")
    _parser(fake).convert(b"%PDF-1.4", ".PDF")
    assert fake.calls[0]["file_extension"] == ".pdf"  # normalised to lowercase


def test_convert_passes_bytes_to_converter():
    fake = _FakeConverter()
    payload = b"%PDF-1.4 hello world"
    _parser(fake).convert(payload, ".pdf")
    assert fake.calls[0]["bytes"] == payload


def test_convert_does_not_swallow_converter_errors():
    """markitdown parse errors (corrupt PDF, encryption) must surface
    to the caller — the import handler translates them into a
    ``Material.mark_failed`` with the original message."""
    fake = _FakeConverter(raise_exc=RuntimeError("corrupt PDF"))
    with pytest.raises(RuntimeError, match="corrupt PDF"):
        _parser(fake).convert(b"%PDF-bad", ".pdf")


# --------------------------------------------------------------------------
# convert — error paths


def test_convert_rejects_unsupported_extension():
    fake = _FakeConverter()
    with pytest.raises(UnsupportedFormatError) as exc:
        _parser(fake).convert(b"hello", ".docx")
    assert ".docx" in str(exc.value)
    assert fake.calls == []  # must not be called


def test_convert_rejects_oversized_bytes():
    fake = _FakeConverter()
    big = b"x" * 10_000
    with pytest.raises(ValidationError) as exc:
        _parser(max_bytes=1_000).convert(big, ".pdf")
    assert "size" in str(exc.value).lower() or "exceeds" in str(exc.value).lower()
    assert fake.calls == []  # must not be called


def test_convert_returns_empty_for_empty_bytes():
    """Empty bytes (blank PDF page, zero-byte upload) yields empty
    string — the import handler can then record a zero-chunk import
    and the user sees an honest 'no content' result."""
    fake = _FakeConverter()
    assert _parser(fake).convert(b"", ".pdf") == ""
    assert fake.calls == []  # short-circuit before any markitdown call


def test_convert_handles_none_text_content():
    """If the converter returns a result with ``text_content=None``
    (some markitdown versions do this for fully-graphic PDFs), we
    coerce to empty string rather than propagate ``None``."""
    fake = MagicMock()
    fake.convert_stream.return_value = _FakeResult(None)
    fake.convert_stream.return_value.text_content = None  # be explicit
    out = _parser(fake).convert(b"%PDF-fake", ".pdf")
    assert out == ""


# --------------------------------------------------------------------------
# Lazy converter instantiation


def test_markitdown_not_imported_until_first_convert():
    """Module-level import of ``markitdown_parser`` must NOT pull in
    ``markitdown`` itself (so a worker that never imports a PDF pays
    no startup cost). Verifying this exactly is tricky — at minimum
    we can confirm the converter is None after construction and
    only set after a convert call."""
    p = MarkitdownParser()
    assert p._converter is None
    # Calling supports() / converting nothing should not instantiate.
    assert p.supports(".pdf") is True
    assert p._converter is None
    # Empty bytes short-circuits before instantiating too.
    assert p.convert(b"", ".pdf") == ""
    assert p._converter is None


# --------------------------------------------------------------------------
# End-to-end with a real PDF (canary for markitdown API drift)


@pytest.mark.slow
def test_real_pdf_conversion_returns_extracted_text():
    """Generate a one-page PDF with reportlab, convert it via the real
    markitdown stack, confirm the text comes back.

    Marked ``slow`` because markitdown does pdfminer parsing. Skipped
    automatically on fast feedback loops via ``-m 'not slow'``."""
    pdf_bytes = _real_pdf_bytes("Hello PDF World")
    # Build a parser WITHOUT a fake converter so we hit the real path.
    p = MarkitdownParser()
    text = p.convert(pdf_bytes, ".pdf")
    # pdfminer emits text in reading order; the exact whitespace varies
    # by parser version. Just assert the key substring is present.
    assert "Hello PDF World" in text, f"missing text in: {text!r}"