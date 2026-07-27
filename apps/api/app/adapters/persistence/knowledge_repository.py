"""Knowledge base persistence adapter (US3).

Implements MaterialRepository port + DirectoryRepository port. Note that
`Material` entity stores `import_error` (jsonb) + `retry_count` per the recent
change (see data-model.md §2.7) and `payload_cache` (jsonb) so retry can
re-derive the original payload without re-fetching from the client.
"""
from __future__ import annotations

import uuid

from pgvector.sqlalchemy import Vector
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.application.ports.material_repository import RetrievedChunk
from app.domain.knowledge.material import Directory, Material, MaterialChunk
from app.infrastructure.db.models import (
    DirectoryORM,
    MaterialChunkORM,
    MaterialEmbeddingORM,
    MaterialORM,
)


class MaterialRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, material: Material) -> None:
        orm = MaterialORM(
            id=material.id,
            name=material.name,
            material_type=material.material_type,
            directory_id=material.directory_id,
            status=material.status,
            tags=material.tags,
            source_task_id=material.source_task_id,
            import_error=material.import_error,
            retry_count=material.retry_count,
            payload_cache=material.payload_cache,
        )
        self._session.add(orm)
        await self._session.flush()

    async def get(self, material_id: uuid.UUID) -> Material | None:
        row = (
            await self._session.execute(select(MaterialORM).where(MaterialORM.id == material_id))
        ).scalar_one_or_none()
        return self._from_orm(row) if row else None

    async def update(self, material: Material) -> None:
        row = (
            await self._session.execute(select(MaterialORM).where(MaterialORM.id == material.id))
        ).scalar_one()
        row.status = material.status
        row.tags = material.tags
        row.import_error = material.import_error
        row.retry_count = material.retry_count
        row.name = material.name
        row.payload_cache = material.payload_cache
        row.directory_id = material.directory_id
        await self._session.flush()

    async def delete(self, material_id: uuid.UUID) -> None:
        await self._session.execute(delete(MaterialORM).where(MaterialORM.id == material_id))
        await self._session.flush()

    async def list_in_directory(self, directory_id: uuid.UUID) -> list[Material]:
        stmt = (
            select(MaterialORM)
            .where(MaterialORM.directory_id == directory_id)
            .order_by(MaterialORM.updated_at.desc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._from_orm(r) for r in rows]

    async def search_by_keyword(self, keyword: str, limit: int = 20) -> list[Material]:
        stmt = (
            select(MaterialORM)
            .where(MaterialORM.name.ilike(f"%{keyword}%"))
            .order_by(MaterialORM.updated_at.desc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._from_orm(r) for r in rows]

    async def search_with_filters(
        self,
        *,
        directory_id: uuid.UUID | None = None,
        status: str | None = None,
        keyword: str | None = None,
        tags: list[str] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Material]:
        stmt = select(MaterialORM).order_by(MaterialORM.updated_at.desc())
        if directory_id is not None:
            stmt = stmt.where(MaterialORM.directory_id == directory_id)
        if status is not None:
            stmt = stmt.where(MaterialORM.status == status)
        if keyword:
            stmt = stmt.where(MaterialORM.name.ilike(f"%{keyword}%"))
        if tags:
            # ANY(:tags) on a JSONB array column — matches if the material's tag
            # list contains at least one of the requested tags.
            stmt = stmt.where(MaterialORM.tags.op("?|")(tags))
        stmt = stmt.limit(limit).offset(offset)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._from_orm(r) for r in rows]

    async def find_by_name_in_directory(
        self, directory_id: uuid.UUID | None, name: str
    ) -> Material | None:
        stmt = select(MaterialORM).where(MaterialORM.name == name)
        if directory_id is None:
            stmt = stmt.where(MaterialORM.directory_id.is_(None))
        else:
            stmt = stmt.where(MaterialORM.directory_id == directory_id)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._from_orm(row) if row else None

    async def add_chunk(self, chunk: MaterialChunk) -> None:
        orm = MaterialChunkORM(
            id=chunk.id,
            material_id=chunk.material_id,
            ordinal=chunk.ordinal,
            content_md=chunk.content_md,
            token_count=chunk.token_count,
        )
        self._session.add(orm)
        await self._session.flush()

    async def get_chunks(
        self, material_id: uuid.UUID, limit: int = 200, offset: int = 0
    ) -> list[MaterialChunk]:
        stmt = (
            select(MaterialChunkORM)
            .where(MaterialChunkORM.material_id == material_id)
            .order_by(MaterialChunkORM.ordinal.asc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._chunk_from_orm(r) for r in rows]

    @staticmethod
    def _chunk_from_orm(row: MaterialChunkORM) -> MaterialChunk:
        return MaterialChunk(
            id=row.id,
            created_at=row.created_at,
            material_id=row.material_id,
            ordinal=row.ordinal,
            content_md=row.content_md,
            token_count=row.token_count,
        )

    async def chunk_count(self, material_id: uuid.UUID) -> int:
        stmt = (
            select(func.count())
            .select_from(MaterialChunkORM)
            .where(MaterialChunkORM.material_id == material_id)
        )
        result = await self._session.execute(stmt)
        return int(result.scalar() or 0)

    async def search_chunks_by_vector(
        self,
        query_vec: list[float],
        *,
        material_ids: list[uuid.UUID] | None = None,
        limit: int = 10,
    ) -> list[RetrievedChunk]:
        """ANN over ``material_embeddings`` using pgvector cosine_distance.

        ``query_vec`` must match the column dimension (256). The retriever
        node owns producing a vector of the right size via the configured
        Embedder. Scope by ``material_ids`` when the task pinned specific
        materials (``selected_material_ids``); pass ``None`` to search the
        whole READY corpus.

        Ordering: ascending cosine distance (lower = more similar). We
        do not impose a similarity floor — the retriever node decides how
        many chunks it wants and whether to filter by score.

        Note: ``material_embeddings`` only carries ``chunk_id`` (FK →
        ``material_chunks.id``); ``material_id`` lives on ``material_chunks``.
        When scoping by ``material_ids`` we therefore JOIN through
        ``material_chunks`` and filter there. SQL planner can push the
        predicate past the JOIN and still use the HNSW index on
        ``material_embeddings.embedding``.
        """
        chunk_alias = aliased(MaterialChunkORM)

        dist = MaterialEmbeddingORM.embedding.cosine_distance(query_vec).label("dist")
        stmt = (
            select(
                MaterialEmbeddingORM.chunk_id,
                MaterialEmbeddingORM.id,
                dist,
            )
            .join(chunk_alias, chunk_alias.id == MaterialEmbeddingORM.chunk_id)
            .order_by(dist)
            .limit(limit)
        )
        if material_ids:
            stmt = stmt.where(chunk_alias.material_id.in_(material_ids))

        rows = (await self._session.execute(stmt)).all()

        # Hydrate the chunk rows so the caller gets content_md + ordinal
        # without a second roundtrip per chunk.
        chunk_ids = [r.chunk_id for r in rows]
        chunk_map: dict = {}
        if chunk_ids:
            chunk_stmt = select(MaterialChunkORM).where(MaterialChunkORM.id.in_(chunk_ids))
            chunk_rows = (await self._session.execute(chunk_stmt)).scalars().all()
            chunk_map = {c.id: c for c in chunk_rows}

        out: list[RetrievedChunk] = []
        for r in rows:
            c = chunk_map.get(r.chunk_id)
            if c is None:
                continue
            out.append(
                RetrievedChunk(
                    chunk_id=c.id,
                    material_id=c.material_id,
                    ordinal=c.ordinal,
                    content_md=c.content_md,
                    distance=float(r.dist) if r.dist is not None else None,
                )
            )
        return out

    @staticmethod
    def _from_orm(row: MaterialORM) -> Material:
        return Material(
            id=row.id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            name=row.name,
            material_type=row.material_type,
            directory_id=row.directory_id,
            status=row.status,
            tags=row.tags or [],
            source_task_id=row.source_task_id,
            import_error=row.import_error,
            retry_count=row.retry_count or 0,
            payload_cache=row.payload_cache,
        )


class DirectoryRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, directory: Directory) -> None:
        orm = DirectoryORM(
            id=directory.id,
            name=directory.name,
            parent_id=directory.parent_id,
            path=directory.path,
        )
        self._session.add(orm)
        await self._session.flush()

    async def get(self, directory_id: uuid.UUID) -> Directory | None:
        row = (
            await self._session.execute(
                select(DirectoryORM).where(DirectoryORM.id == directory_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return Directory(id=row.id, name=row.name, parent_id=row.parent_id, path=row.path)

    async def list_tree(self) -> list[Directory]:
        stmt = select(DirectoryORM).order_by(DirectoryORM.path.asc())
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            Directory(id=r.id, name=r.name, parent_id=r.parent_id, path=r.path) for r in rows
        ]