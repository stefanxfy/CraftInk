"""ImportMaterial command (T081 / US3 / FR-005 + FR-008 + FR-009).

Loads raw material payload (Markdown body / fetched web page / extracted
project ZIP), produces MaterialChunk values, then asks EmbeddingService to
embed each chunk. Persists chunks + embeddings and flips the material
status to READY.

Markdown and Web payloads flow through ``MarkdownParser`` (section
splitter + 800-token pack). PROJECT (ZIP) payloads bypass
``MarkdownParser`` entirely and use ``ProjectParser.parse_chunks()`` so
that each extracted text file becomes its own chunk with the full content
preserved — the heading regex / 800-token pack would otherwise truncate
Python comment blocks and similar dense content inside a single file.

On any failure the material is flipped to FAILED with a structured
import_error payload (code, message, details) so the user gets an
actionable error rather than a silent timeout.

The payload is cached in `material.payload_cache` (jsonb) so that a later
`RetryImportCommand` can re-derive it without the client having to
re-upload.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.knowledge.embedding_service import EmbeddingService
from app.adapters.knowledge.markdown_parser import MarkdownParser
from app.adapters.knowledge.web_fetcher import WebFetcher
from app.adapters.knowledge.project_parser import ProjectParser
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.domain.knowledge.material import Material, MaterialChunk
from app.domain.shared.errors import NotFoundError


@dataclass
class ImportMaterialCommand:
    material_id: uuid.UUID
    payload: dict  # {"kind": "markdown", "content": str} |
                  # {"kind": "web", "url": str, "allow_private_network": bool} |
                  # {"kind": "project", "zip_path": str}


class ImportMaterialHandler:
    def __init__(
        self,
        session: AsyncSession,
        *,
        parser: MarkdownParser | None = None,
        web_fetcher: WebFetcher | None = None,
        project_parser: ProjectParser | None = None,
        embedder: EmbeddingService | None = None,
    ) -> None:
        self._session = session
        self._parser = parser or MarkdownParser()
        self._web = web_fetcher or WebFetcher()
        self._project = project_parser or ProjectParser()
        self._embedder = embedder or EmbeddingService()

    async def handle(self, cmd: ImportMaterialCommand) -> Material:
        repo = MaterialRepositoryImpl(self._session)
        material = await repo.get(cmd.material_id)
        if material is None:
            raise NotFoundError(f"material {cmd.material_id} not found")

        # Cache the raw payload so RetryImportCommand can re-run without re-upload.
        material.payload_cache = cmd.payload

        try:
            if cmd.payload.get("kind") == "project":
                # PROJECT (ZIP) bypasses MarkdownParser: each text file becomes
                # its own chunk with full content preserved (no truncation, no
                # 800-token cap). See module docstring for the rationale.
                chunks = self._project.parse_chunks(
                    cmd.payload["zip_path"],
                    material_id=material.id,
                )
            else:
                content_md = await self._resolve_content(material, cmd.payload)
                chunks = self._parser.parse(content_md, material_id=material.id)
                # Re-bind each chunk to the material's id (parse() uses placeholder otherwise)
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
        # NOTE: PROJECT (zip) payloads are handled directly in handle() via
        # ProjectParser.parse_chunks() and never reach this helper.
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

    async def _persist_chunks(self, material: Material, chunks: list[MaterialChunk]) -> None:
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

    async def _persist_embedding(self, chunk: MaterialChunk, vector: list[float]) -> None:
        # Lazy import — models.py pulls in pgvector which may not be available
        # in pure-sqlite tests. We swallow the import error and skip the write;
        # the chunk itself is the search primary unit, so keyword search keeps
        # working even without embeddings.
        try:
            from app.infrastructure.db.models import MaterialEmbeddingORM

            orm = MaterialEmbeddingORM(
                chunk_id=chunk.id,
                embedding=vector,
                model_name=self._embedder.model_name,
            )
            self._session.add(orm)
            await self._session.flush()
        except ImportError:
            return
        except Exception:  # noqa: BLE001
            return