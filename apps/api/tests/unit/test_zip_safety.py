"""Unit tests for ProjectParser (T079 / US3 / FR-005).

Covers: empty zip, exclusion of `node_modules` / `.git` / `dist`, extraction
of known text extensions, skipping binary / non-text files, and the total
bytes cap that flips `truncated=True`.
"""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from app.adapters.knowledge.project_parser import ProjectParser
from app.domain.shared.errors import SecurityError


def _make_zip(path: Path, files: dict[str, str | bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def test_empty_zip_produces_empty_extraction(tmp_path: Path):
    zip_path = _make_zip(tmp_path / "empty.zip", {})
    extraction = ProjectParser().parse(str(zip_path), project_name="empty")
    assert extraction.content_md == ""
    assert extraction.file_count == 0
    assert extraction.truncated is False


def test_skips_node_modules_and_git_dirs(tmp_path: Path):
    zip_path = _make_zip(
        tmp_path / "demo.zip",
        {
            "node_modules/index.js": "module.exports = 1;\n",
            ".git/config": "git config",
            "src/main.py": "print('hello')\n",
            "README.md": "# Project\n",
        },
    )
    extraction = ProjectParser().parse(str(zip_path), project_name="demo")
    assert "node_modules" not in extraction.content_md
    assert ".git" not in extraction.content_md
    assert "src/main.py" in extraction.content_md
    assert "README.md" in extraction.content_md
    assert extraction.file_count == 2


def test_includes_known_text_extensions(tmp_path: Path):
    zip_path = _make_zip(
        tmp_path / "demo.zip",
        {
            "main.py": "x = 1\n",
            "app.ts": "export const a = 1;\n",
            "config.json": '{"k": "v"}',
            "data.yaml": "k: v\n",
            "Cargo.toml": "[package]\nname='x'\n",
        },
    )
    extraction = ProjectParser().parse(str(zip_path), project_name="demo")
    for name in ("main.py", "app.ts", "config.json", "data.yaml", "Cargo.toml"):
        assert name in extraction.content_md, f"missing {name}"
    assert extraction.file_count == 5


def test_skips_binary_files(tmp_path: Path):
    binary = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
    zip_path = _make_zip(
        tmp_path / "demo.zip",
        {
            "image.png": binary,
            "main.py": "print(1)\n",
        },
    )
    extraction = ProjectParser().parse(str(zip_path), project_name="demo")
    assert "image.png" not in extraction.content_md
    assert "main.py" in extraction.content_md
    assert extraction.file_count == 1


def test_total_size_cap_truncates(tmp_path: Path):
    # 5 files of ~1KB each → easy; force truncation with a 1KB cap
    files = {f"file_{i}.txt": "x" * 1024 for i in range(5)}
    zip_path = _make_zip(tmp_path / "demo.zip", files)
    # Header per file + content ≈ 64 + 1024 = ~1088 bytes / file.
    # 2KB cap should let through only 1 file before truncating.
    parser = ProjectParser(max_total_bytes=2_000)
    extraction = parser.parse(str(zip_path), project_name="demo")
    assert extraction.truncated is True
    assert extraction.file_count < 5


def test_zip_safety_guard_rejects_traversal(tmp_path: Path):
    # Construct a zip with `..` entry — ZipSafetyGuard must reject it.
    zip_path = tmp_path / "evil.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("../escaped.txt", "hi")
    parser = ProjectParser()
    with pytest.raises(SecurityError):
        parser.parse(str(zip_path), project_name="evil")


def test_zip_safety_guard_rejects_corrupt(tmp_path: Path):
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"NOT A ZIP")
    parser = ProjectParser()
    with pytest.raises(SecurityError):
        parser.parse(str(bad), project_name="bad")


def test_per_file_size_limit_skips_oversized(tmp_path: Path):
    huge = "x" * (2 * 1024 * 1024)  # 2 MB
    zip_path = _make_zip(
        tmp_path / "demo.zip",
        {
            "huge.py": huge,
            "small.py": "print(1)\n",
        },
    )
    parser = ProjectParser(max_file_bytes=1 * 1024 * 1024)
    extraction = parser.parse(str(zip_path), project_name="demo")
    assert "huge.py" not in extraction.content_md
    assert "small.py" in extraction.content_md
    assert extraction.file_count == 1


def test_unicode_decode_errors_are_skipped(tmp_path: Path):
    # Latin-1 encoded content (not valid utf-8) → skipped
    zip_path = _make_zip(
        tmp_path / "demo.zip",
        {
            "latin.txt": b"caf\xe9",
            "valid.py": "# -*- coding: utf-8 -*-\nprint('é')\n",
        },
    )
    extraction = ProjectParser().parse(str(zip_path), project_name="demo")
    assert "valid.py" in extraction.content_md
    assert extraction.file_count == 1


def test_extracts_to_tempdir_and_cleans_up(tmp_path: Path):
    zip_path = _make_zip(tmp_path / "demo.zip", {"main.py": "x = 1\n"})
    ProjectParser().parse(str(zip_path), project_name="demo")
    # No stray craftink_proj_* directories should remain in tmp_path.
    leftovers = list(tmp_path.glob("craftink_proj_*"))
    assert leftovers == []