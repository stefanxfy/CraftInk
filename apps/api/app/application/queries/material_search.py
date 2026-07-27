"""SearchMaterialQuery (T082 / US3 / FR-006).

Hybrid filter over materials:
  - directory_id / status / tags → SQL ILIKE / ANY(:tags) via repository.
  - keyword → name ILIKE; if pg_trgm is available, also searches the chunk
    table by content similarity and unions the material ids (so a chunk
    mentions a word even when the material name does not).
  - Without any filter, returns all materials ordered by updated_at DESC.

Behaviour degrades gracefully when pg_trgm is not installed: the
similarity step is wrapped in try/except, so keyword search still
returns the ILIKE-only results.
"""
from __future__ import annotations

import uuid
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.knowledge.embedding_service import EmbeddingService
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.domain.knowledge.material import Material


class SearchMaterialQuery:
    def __init__(
        self,
        session: AsyncSession,
        *,
        embedder: EmbeddingService | None = None,
    ) -> None:
        self._session = session
        self._repo = MaterialRepositoryImpl(session)
        self._embedder = embedder or EmbeddingService()

    async def execute(
        self,
        *,
        directory_id: Optional[uuid.UUID] = None,
        status: Optional[str] = None,
        keyword: Optional[str] = None,
        tags: Optional[list[str]] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Material]:
        base = await self._repo.search_with_filters(
            directory_id=directory_id,
            status=status,
            keyword=keyword,
            tags=tags,
            limit=limit + offset + 50,  # over-fetch so we can union chunk matches
            offset=0,
        )
        seen = {m.id: m for m in base}

        if keyword:
            chunk_hits = await self._chunk_similarity_search(keyword, limit=50)
            for material_id in chunk_hits:
                if material_id in seen:
                    continue
                material = await self._repo.get(material_id)
                if material is not None:
                    seen[material_id] = material

        ordered = sorted(seen.values(), key=lambda m: m.updated_at, reverse=True)
        return ordered[offset : offset + limit]

    async def _chunk_similarity_search(self, keyword: str, *, limit: int) -> list[uuid.UUID]:
        """Try pg_trgm `similarity(content_md, :kw)`. Falls back to empty list
        if the extension is not installed or the query errors out."""
        try:
            stmt = text(
                """
                SELECT material_id
                FROM material_chunks
                WHERE content_md % :kw
                ORDER BY similarity(content_md, :kw) DESC
                LIMIT :lim
                """
            )
            rows = await self._session.execute(stmt, {"kw": keyword, "lim": limit})
            return [row[0] for row in rows.all()]
        except Exception:  # noqa: BLE001 — pg_trgm missing, schema mismatch, etc.
            return []