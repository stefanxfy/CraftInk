"""Project ZIP parser for material import (T079 / US3 / FR-005 + FR-008).

Two entry points share the same extraction pipeline:

  * ``parse(zip_path, *, project_name) -> ProjectExtraction`` — joins every
    text file into one Markdown bundle and returns it (used for HTTP status
    / preview payloads; unchanged behaviour).
  * ``parse_chunks(zip_path, *, material_id) -> list[MaterialChunk]`` —
    returns **one MaterialChunk per text file**, full content preserved
    (including Python comments, heredocs, etc.) with no token cap.

The second path is what ``ImportMaterialHandler`` uses for PROJECT-type
imports so the chunks survive the heading regex / 800-token pack of the
generic ``MarkdownParser`` — that pipeline would otherwise split a file
like ``prompts.py`` (which contains a multi-line ``# replanner_prompt``
comment block) at any ``# xxx`` / ``## path`` heading boundary and
truncate the comment out of the chunk.

Pipeline shared by both:
  1. ``ZipSafetyGuard().scan(zip_path)`` — rejects path traversal / symlinks /
     oversize / too-many-files / corrupt archives before any extraction.
  2. Extract to a temp directory (cleaned up via ``TemporaryDirectory``
     context manager when the call exits).
  3. Walk the tree, skipping excluded paths: any component starting with
     ``.`` (hidden files / dirs — covers ``.env``, ``.eslintrc.json``,
     ``.secret/``, etc.) plus the explicit ``EXCLUDE_DIRS`` set
     (``node_modules``, ``dist``, ``build``, ``__pycache__``, ``venv``,
     ``target``, ``coverage``, …) and non-text / binary extensions.
  4. For each text file: read as utf-8 (skip on decode errors), enforce a
     per-file byte cap.
"""
from __future__ import annotations

import tempfile
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.adapters.knowledge.tokenizer import TokenCounter, count_bge_m3_tokens
from app.adapters.knowledge.tree_sitter_parser import EXTENSION_TO_GRAMMAR, TreeSitterParser
from app.domain.knowledge.material import MaterialChunk, ProjectExtraction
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
        token_counter: TokenCounter | None = None,
        tree_sitter_parser: TreeSitterParser | None = None,
    ) -> None:
        self._max_total = max_total_bytes or self.DEFAULT_MAX_TOTAL_BYTES
        self._max_file = max_file_bytes or self.MAX_FILE_BYTES
        # Production: bge-m3 token counter (lazy-loaded once per process).
        # Tests: inject a fast ``lambda text: int`` to avoid the HF download.
        self._token_counter: TokenCounter = token_counter or count_bge_m3_tokens
        # M8 (2026-08-03): code files inside the ZIP are chunked at
        # function/class level via tree-sitter (selection doc §2.3 / §3.3),
        # not wrapped as one file-level Markdown block. Shares the same
        # token counter so chunk sizes are consistent. Injectable for tests.
        self._tree_sitter: TreeSitterParser = tree_sitter_parser or TreeSitterParser(
            token_counter=self._token_counter
        )

    # ------------------------------------------------------------------ public

    def parse(self, zip_path: str, *, project_name: str) -> ProjectExtraction:
        """Extract the ZIP and return a Markdown bundle (joined)."""
        blocks: list[str] = []
        total_bytes = 0
        truncated = False
        file_count = 0

        with _extracted_tmp(zip_path) as tmp_path:
            for file_path in sorted(_iter_files(tmp_path)):
                rel_content = self._read_text_file(file_path, tmp_path)
                if rel_content is None:
                    continue
                rel, content = rel_content
                file_count += 1
                block = _format_block(rel, content)
                encoded_size = len(block.encode("utf-8"))
                if total_bytes + encoded_size > self._max_total:
                    truncated = True
                    break
                blocks.append(block)
                total_bytes += encoded_size

        content_md = "\n\n".join(blocks)
        return ProjectExtraction(
            name=project_name,
            content_md=content_md,
            file_count=file_count,
            truncated=truncated,
        )

    def parse_chunks(
        self,
        zip_path: str,
        *,
        material_id: uuid.UUID,
    ) -> list[MaterialChunk]:
        """Extract the ZIP and return MaterialChunks per text file.

        Routing (M8, 2026-08-03 — selection doc §2.3 / §3.3: "文件级包装
        改为 tree-sitter 函数级切分"):
          - **Code files** (``.py/.ts/.tsx/.js/.jsx/.go/.rs/.java`` — the
            ``EXTENSION_TO_GRAMMAR`` keys) → ``TreeSitterParser.parse_file``
            → one chunk per top-level function / class / export.
          - **Text / markdown / config** (everything else in ``TEXT_EXT``)
            → one file-level wrapper chunk, full content preserved — these
            have no AST worth splitting on.

        Ordinals are renumbered continuously across the whole project so
        the returned list is dense regardless of how many chunks each
        file produced.

        Raises ``ValueError`` when the archive contains no readable text
        (matches the contract ``ImportMaterialHandler`` expects for
        failed imports).
        """
        chunks: list[MaterialChunk] = []
        next_ordinal = 0

        with _extracted_tmp(zip_path) as tmp_path:
            for file_path in sorted(_iter_files(tmp_path)):
                rel_content = self._read_text_file(file_path, tmp_path)
                if rel_content is None:
                    continue
                rel, content = rel_content
                for chunk in self._chunk_one_file(rel, content, material_id):
                    chunk.ordinal = next_ordinal
                    next_ordinal += 1
                    chunks.append(chunk)

        if not chunks:
            raise ValueError("project archive contained no readable text")
        return chunks

    def _chunk_one_file(
        self,
        rel: Path,
        content: str,
        material_id: uuid.UUID,
    ) -> list[MaterialChunk]:
        """Chunk one extracted file. Code extensions → tree-sitter
        (function/class level); text/markdown → file-level wrapper.

        If tree-sitter returns ``[]`` for a code file (empty / degenerate
        AST), we fall through to the file-level wrapper so the file is
        still represented in the KB rather than silently dropped.
        """
        if rel.suffix.lower() in EXTENSION_TO_GRAMMAR:
            ast_chunks = self._tree_sitter.parse_file(
                file_path=rel,
                content=content,
                material_id=material_id,
            )
            if ast_chunks:
                return ast_chunks
        return [self._file_level_chunk(rel, content, material_id)]

    def _file_level_chunk(
        self,
        rel: Path,
        content: str,
        material_id: uuid.UUID,
    ) -> MaterialChunk:
        """Wrap a whole file as one chunk (text / markdown / fallback)."""
        block = _format_block(rel, content)
        return MaterialChunk(
            material_id=material_id,
            ordinal=0,  # renumbered by the caller (parse_chunks)
            content_md=block,
            token_count=self._token_counter(block),
        )

    # ------------------------------------------------------------------ shared

    def _read_text_file(
        self,
        file_path: Path,
        tmp_path: Path,
    ) -> tuple[Path, str] | None:
        """Return ``(rel_path, content)`` if the file is a readable text file.

        Returns ``None`` for excluded paths, non-text extensions, files
        exceeding ``max_file_bytes``, and files that fail strict utf-8
        decoding. Mirrors the historical skip rules so both ``parse()``
        and ``parse_chunks()`` produce consistent file counts.
        """
        rel = file_path.relative_to(tmp_path)
        if _is_excluded(rel):
            return None
        ext = file_path.suffix.lower()
        if ext not in self.TEXT_EXT:
            return None
        try:
            size = file_path.stat().st_size
            if size > self._max_file:
                return None
            content = file_path.read_text(encoding="utf-8", errors="strict")
        except (UnicodeDecodeError, OSError):
            return None
        return rel, content


# ---------------------------------------------------------------------- helpers


@contextmanager
def _extracted_tmp(zip_path: str) -> Iterator[Path]:
    """Run ZipSafetyGuard, extract to a temp dir, yield its path, then clean up."""
    ZipSafetyGuard().scan(zip_path)
    with tempfile.TemporaryDirectory(prefix="craftink_proj_") as tmp:
        tmp_path = Path(tmp)
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(tmp_path)
        yield tmp_path


def _iter_files(root: Path) -> Iterator[Path]:
    for path in root.rglob("*"):
        if path.is_file():
            yield path


def _is_excluded(rel_path: Path) -> bool:
    # Hidden files / directories: any path component starting with "." is
    # excluded by default — these are commonly dotenv secrets, IDE state,
    # CI configs (.github/, .circleci/), formatter configs (.eslintrc.json,
    # .prettierrc.json), shell rc files, etc. and should never enter the KB
    # without an explicit user opt-in. The check catches both standalone
    # hidden files (".env" in root, "src/.env") and hidden directories not
    # already named in EXCLUDE_DIRS (".config/", ".secret/", ".local/").
    if any(part.startswith(".") for part in rel_path.parts):
        return True
    return any(part in ProjectParser.EXCLUDE_DIRS for part in rel_path.parts)


def _format_block(rel_path: Path, content: str) -> str:
    lang = rel_path.suffix.lstrip(".") or ""
    return f"## {rel_path.as_posix()}\n```{lang}\n{content.rstrip()}\n```"


__all__ = ["ProjectParser", "SecurityError"]