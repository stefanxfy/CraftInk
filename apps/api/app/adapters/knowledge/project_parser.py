"""Project ZIP parser for material import (T079 / US3 / FR-005 + FR-008).

Pipeline:
  1. `ZipSafetyGuard().scan(zip_path)` — rejects path traversal / symlinks /
     oversize / too-many-files / corrupt archives before any extraction.
  2. Extract to a temp directory (we never process the original archive in
     place; tmpdir is cleaned up by the caller via Celery's finally block).
  3. Walk the tree, skipping excluded directories (node_modules, .git, dist,
     build, etc.) and binary / non-text extensions.
  4. For each text file: read as utf-8 (silently skip on decode errors),
     append `## {relpath}\n```lang\n{content}\n```` to a Markdown body.
  5. Enforce a hard total-bytes cap. When exceeded, truncate the body and
     mark `truncated=True` — we never silently drop files but we never blow
     up the import either.

Files with non-UTF-8 bytes are skipped (counted in the truncation metadata)
rather than rejected; the goal here is to be permissive about source code
imports while still bounding total payload size.
"""
from __future__ import annotations

import os
import tempfile
import zipfile
from pathlib import Path

from app.domain.knowledge.material import ProjectExtraction
from app.domain.shared.errors import SecurityError
from app.infrastructure.security.zip_guard import ZipSafetyGuard


class ProjectParser:
    EXCLUDE_DIRS = frozenset(
        {
            "node_modules",
            ".git",
            ".hg",
            ".svn",
            "dist",
            "build",
            "out",
            "__pycache__",
            ".venv",
            "venv",
            "target",
            ".next",
            ".turbo",
            ".cache",
            "coverage",
            ".idea",
            ".vscode",
        }
    )
    TEXT_EXT = frozenset(
        {
            ".md",
            ".mdx",
            ".txt",
            ".rst",
            ".py",
            ".ts",
            ".tsx",
            ".js",
            ".jsx",
            ".mjs",
            ".cjs",
            ".json",
            ".jsonc",
            ".yaml",
            ".yml",
            ".toml",
            ".ini",
            ".cfg",
            ".conf",
            ".css",
            ".scss",
            ".less",
            ".html",
            ".htm",
            ".xml",
            ".go",
            ".rs",
            ".java",
            ".kt",
            ".kts",
            ".rb",
            ".php",
            ".c",
            ".h",
            ".cc",
            ".cpp",
            ".hpp",
            ".cs",
            ".swift",
            ".sh",
            ".bash",
            ".zsh",
            ".sql",
            ".proto",
        }
    )
    DEFAULT_MAX_TOTAL_BYTES = 20 * 1024 * 1024  # 20 MB
    MAX_FILE_BYTES = 1 * 1024 * 1024  # 1 MB per single file

    def __init__(
        self,
        *,
        max_total_bytes: int | None = None,
        max_file_bytes: int | None = None,
    ) -> None:
        self._max_total = max_total_bytes or self.DEFAULT_MAX_TOTAL_BYTES
        self._max_file = max_file_bytes or self.MAX_FILE_BYTES

    def parse(self, zip_path: str, *, project_name: str) -> ProjectExtraction:
        """Extract the ZIP and return a Markdown bundle."""
        ZipSafetyGuard().scan(zip_path)

        with tempfile.TemporaryDirectory(prefix="craftink_proj_") as tmp:
            tmp_path = Path(tmp)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(tmp_path)

            chunks: list[str] = []
            total_bytes = 0
            truncated = False
            file_count = 0
            skipped = 0

            for file_path in sorted(_iter_files(tmp_path)):
                rel = file_path.relative_to(tmp_path)
                if _is_excluded(rel):
                    skipped += 1
                    continue
                ext = file_path.suffix.lower()
                if ext not in self.TEXT_EXT:
                    skipped += 1
                    continue
                try:
                    size = file_path.stat().st_size
                    if size > self._max_file:
                        # Skip but record
                        skipped += 1
                        continue
                    content = file_path.read_text(encoding="utf-8", errors="strict")
                except (UnicodeDecodeError, OSError):
                    skipped += 1
                    continue

                file_count += 1
                block = _format_block(rel, content)
                encoded_size = len(block.encode("utf-8"))
                if total_bytes + encoded_size > self._max_total:
                    truncated = True
                    break
                chunks.append(block)
                total_bytes += encoded_size

            content_md = "\n\n".join(chunks)
            return ProjectExtraction(
                name=project_name,
                content_md=content_md,
                file_count=file_count,
                truncated=truncated,
            )


def _iter_files(root: Path):
    for path in root.rglob("*"):
        if path.is_file():
            yield path


def _is_excluded(rel_path: Path) -> bool:
    return any(part in ProjectParser.EXCLUDE_DIRS for part in rel_path.parts)


def _format_block(rel_path: Path, content: str) -> str:
    lang = rel_path.suffix.lstrip(".") or ""
    return f"## {rel_path.as_posix()}\n```{lang}\n{content.rstrip()}\n```"


__all__ = ["ProjectParser", "SecurityError"]