"""ImportMaterial command (T081 / US3 / FR-005 + FR-008 + FR-009).

Loads raw material payload (Markdown body / fetched web page / extracted
project ZIP / source code file / PDF document), produces MaterialChunk
values, then asks EmbeddingService to embed each chunk. Persists chunks
+ embeddings and flips the material status to READY.

Payload kinds (all kept in ``material.payload_cache`` so retry works):

  ``{"kind": "markdown", "content": str}``
        Direct markdown text → ``MarkdownParser.parse``
  ``{"kind": "web", "url": str, "allow_private_network": bool}``
        URL fetch → ``WebFetcher.fetch`` → ``MarkdownParser.parse``
  ``{"kind": "project", "zip_path": str}``
        ZIP on disk → ``ProjectParser.parse_chunks`` (file-per-chunk)
  ``{"kind": "code", "file_path": str, "content": str}``
        Source-code text → ``TreeSitterParser.parse_file``
        (chunks = top-level functions / classes; metadata carries
        ``file_path / language / symbol_name / symbol_kind / start_line /
        end_line`` per Phase A0's ``chunk_metadata`` JSONB column)
  ``{"kind": "pdf", "file_name": str, "content_b64": str}``
        PDF as base64 in the payload → ``MarkitdownParser.convert`` →
        ``MarkdownParser.parse``. NOTE: only the PDF text is kept;
        images are dropped (Phase A4 deliberate scope cut — see
        ``docs/knowledge-base-rag-tech-selection.md`` §3.6).

For PDF we accept base64 rather than raw bytes because
``payload_cache`` is a JSONB column. The base64 overhead is acceptable
for the A4 era (5 MB PDF → ~6.7 MB stored) and keeps the import
pipeline single-trip. A future polish window can move large PDFs to
S3 and pass an object key instead.

On any failure the material is flipped to FAILED with a structured
import_error payload (code, message, details) so the user gets an
actionable error rather than a silent timeout.

The payload is cached in `material.payload_cache` (jsonb) so that a later
`RetryImportCommand` can re-derive it without the client having to
re-upload.
"""
from __future__ import annotations

import base64
import binascii
import uuid
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.knowledge.embedding_service import EmbeddingService
from app.adapters.knowledge.markdown_parser import MarkdownParser
from app.adapters.knowledge.markitdown_parser import MarkitdownParser
from app.adapters.knowledge.project_parser import ProjectParser
from app.adapters.knowledge.tree_sitter_parser import TreeSitterParser
from app.adapters.knowledge.web_fetcher import WebFetcher
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.domain.knowledge.material import Material, MaterialChunk
from app.domain.shared.errors import NotFoundError, ValidationError


@dataclass
class ImportMaterialCommand:
    material_id: uuid.UUID
    payload: dict  # see module docstring for accepted shapes


class ImportMaterialHandler:
    def __init__(
        self,
        session: AsyncSession,
        *,
        parser: MarkdownParser | None = None,
        web_fetcher: WebFetcher | None = None,
        project_parser: ProjectParser | None = None,
        tree_sitter_parser: TreeSitterParser | None = None,
        markitdown_parser: MarkitdownParser | None = None,
        embedder: EmbeddingService | None = None,
    ) -> None:
        self._session = session
        self._parser = parser or MarkdownParser()
        self._web = web_fetcher or WebFetcher()
        self._project = project_parser or ProjectParser()
        self._tree_sitter = tree_sitter_parser or TreeSitterParser()
        self._markitdown = markitdown_parser or MarkitdownParser()
        self._embedder = embedder or EmbeddingService()

    async def handle(self, cmd: ImportMaterialCommand) -> Material:
        repo = MaterialRepositoryImpl(self._session)
        material = await repo.get(cmd.material_id)
        if material is None:
            raise NotFoundError(f"material {cmd.material_id} not found")

        # Cache the raw payload so RetryImportCommand can re-run without re-upload.
        material.payload_cache = cmd.payload

        try:
            kind = cmd.payload.get("kind")
            if kind == "project":
                # PROJECT (ZIP) bypasses MarkdownParser: each text file becomes
                # its own chunk with full content preserved (no truncation, no
                # token cap). See module docstring for the rationale.
                chunks = self._project.parse_chunks(
                    cmd.payload["zip_path"],
                    material_id=material.id,
                )
            elif kind == "code":
                # CODE → AST-aware chunking (function / class per chunk).
                # Unknown extensions yield [] (parse_file's contract), which
                # flows to the zero-chunk READY branch below.
                chunks = self._tree_sitter.parse_file(
                    file_path=cmd.payload["file_path"],
                    content=cmd.payload["content"],
                    material_id=material.id,
                )
            elif kind == "pdf":
                # PDF → markitdown → MarkdownParser. We re-bind each chunk
                # to the material's id defensively (MarkdownParser already
                # uses the provided material_id, but the re-bind is a no-op
                # safety belt for future parser changes).
                text = self._markitdown.convert(
                    self._decode_pdf_bytes(cmd.payload),
                    file_ext=self._pdf_ext(cmd.payload),
                )
                chunks = self._parser.parse(text, material_id=material.id)
                for chunk in chunks:
                    chunk.material_id = material.id
            else:
                # markdown / web
                content_md = await self._resolve_content(material, cmd.payload)
                chunks = self._parser.parse(content_md, material_id=material.id)
                for chunk in chunks:
                    chunk.material_id = material.id

            await self._persist_chunks(material, chunks)

            material.mark_ready()
            await repo.update(material)
            return material
        except Exception as exc:  # noqa: BLE001 — top-level guard for worker boundary
            # Domain errors (NotFound / Validation / Conflict / Security) carry
            # a structured `code`; anything else is bucketed as EXTERNAL.
            code = getattr(exc, "code", None) or "IMPORT_FAILED"
            details = getattr(exc, "details", {}) or {}
            material.mark_failed({"code": code, "message": str(exc), "details": details})
            await repo.update(material)
            raise

    # ------------------------------------------------------------------ helpers

    async def _resolve_content(self, material: Material, payload: dict) -> str:
        # NOTE: project / code / pdf payloads are handled directly in handle()
        # and never reach this helper.
        kind = payload.get("kind")
        if kind == "markdown":
            return payload["content"]
        if kind == "web":
            page = await self._web.fetch(
                payload["url"],
                allow_private_network=payload.get("allow_private_network", False),
            )
            return page.content_md or ""
        raise ValueError(f"unknown import payload kind: {kind!r}")

    @staticmethod
    def _decode_pdf_bytes(payload: dict) -> bytes:
        """Decode the base64 PDF payload into raw bytes.

        Accepts both ``content_b64`` (preferred, current schema) and
        ``file_bytes`` (legacy — left in for backwards compatibility with
        any payload already cached in production). Raises
        ``ValidationError`` with a stable code on bad input so the
        material is marked FAILED with an actionable message instead of
        a stack trace.
        """
        encoded = payload.get("content_b64") or payload.get("file_bytes")
        if not isinstance(encoded, str) or not encoded:
            raise ValidationError(
                "pdf payload missing base64 content",
                details={"received_keys": sorted(payload.keys())},
            )
        try:
            return base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValidationError(
                "pdf payload content_b64 is not valid base64",
                details={"error": str(exc)},
            ) from exc

    @staticmethod
    def _pdf_ext(payload: dict) -> str:
        """Infer the file extension from ``file_name``; default to ``.pdf``."""
        name = payload.get("file_name") or ""
        if "." in name:
            ext = "." + name.rsplit(".", 1)[-1].lower()
            if len(ext) <= 5:  # guard against absurdly long fake extensions
                return ext
        return ".pdf"

    async def _persist_chunks(self, material: Material, chunks: list[MaterialChunk]) -> None:
        from app.adapters.knowledge.bm25_tokeniser import tokenise_for_bm25

        repo = MaterialRepositoryImpl(self._session)
        if not chunks:
            # Empty markdown / no readable text — material is still READY but
            # has zero chunks. We deliberately don't fail in that case so the
            # user can still see "imported 0 chunks" feedback.
            return
        # Embed in batches to keep memory bounded; 32 chunks ≈ a few KB of vectors.
        BATCH = 32
        for start in range(0, len(chunks), BATCH):
            batch = chunks[start : start + BATCH]
            texts = [c.content_md for c in batch]
            vectors = self._embedder.embed(texts)
            for chunk, vector in zip(batch, vectors):
                await repo.add_chunk(chunk)
                await self._persist_embedding(chunk, vector)
        # Phase B / B6.1: tokenise each chunk for the BM25 inverted index.
        # Mirrors the reimport path so freshly-imported materials appear in
        # BM25 search without needing a reimport. The helper is shared with
        # ``app.worker.tasks.reimport_all`` via ``bm25_tokeniser`` to keep
        # the two paths from drifting on tokenisation rules.
        for chunk in chunks:
            tokens = tokenise_for_bm25(chunk.content_md)
            if not tokens:
                continue
            await repo.add_bm25_terms(chunk.id, tokens)
        await self._session.flush()

    async def _persist_embedding(self, chunk: MaterialChunk, vector: list[float]) -> None:
        """Persist one chunk's embedding row.

        Phase B behaviour (per P10 / §4.3.5 of tech selection):
        - Embedding failures **must be loud** — silently losing a chunk's
          vector means search returns the chunk but never matches it,
          a silent correctness bug. The caller (worker boundary) catches
          the exception and marks the material FAILED with a structured
          error so the user can retry.
        - The previous "swallow ImportError" path is removed along with
          the legacy 256-dim model — production always has
          ``MaterialEmbeddingORM`` available.
        - Writes the 1024-dim vector to ``embedding_v1024`` (the active
          column during the dual-column transition). The legacy 256-dim
          ``embedding`` column is left NULL — search uses the 1024-dim
          column once the cutover migration (0027) drops the old HNSW
          index. See docs/knowledge-base-rag-tech-selection.md §4.4.1.
        """
        # Lazy import — keeps the test-only sqlite path light.
        from app.infrastructure.db.models import MaterialEmbeddingORM

        # M9: write-time dimension guard (selection doc §4.2 second
        # assertion). The model-layer check in ``BgeM3Embedder.embed``
        # catches most model swaps, but an embedder returning the right
        # ``model_name`` yet wrong-dimension vectors would otherwise slip
        # through to pgvector and surface as a cryptic INSERT error deep
        # in the worker transaction. Fail fast here with an actionable
        # message; the caller's ``except`` flips the material to FAILED.
        expected_dim = self._embedder.dimension
        if len(vector) != expected_dim:
            raise RuntimeError(
                f"refusing to persist embedding: vector dim {len(vector)} "
                f"!= declared dim {expected_dim} (embedder="
                f"{self._embedder.model_name})"
            )
        orm = MaterialEmbeddingORM(
            chunk_id=chunk.id,
            embedding_v1024=vector,
            model_name=self._embedder.model_name,
        )
        self._session.add(orm)
        await self._session.flush()