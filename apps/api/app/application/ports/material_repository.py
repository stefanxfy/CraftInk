"""Knowledge material repository port."""
from __future__ import annotations

import dataclasses
import uuid
from typing import Protocol

from app.domain.knowledge.material import Directory, Material, MaterialChunk


@dataclasses.dataclass(frozen=True)
class RetrievedChunk:
    """Lightweight DTO returned by ANN/keyword search — keeps the graph
    + UI decoupled from the ORM row.

    Declared as a frozen dataclass so LangGraph's PostgresSaver can
    msgpack-serialize it into the checkpoint (``_msgpack_default`` handles
    dataclasses via ``EXT_CONSTRUCTOR_KW_ARGS``) and reconstruct it on
    resume. A plain class raised
    ``TypeError: Type is not msgpack serializable: RetrievedChunk``.

    Score fields are populated by the retriever pipeline and survive the
    same msgpack round-trip (defaults kick in for older payloads):

    - ``distance`` — cosine distance for ANN (``None`` for keyword-only).
    - ``bm25_score`` — raw BM25 score from ``search_bm25`` (``None`` if
      the chunk was recalled via ANN-only). Phase C / C2.
    - ``rrf_score`` — Reciprocal Rank Fusion score across the dense +
      BM25 rankings. ``0.0`` until ``rrf_fuse`` (C3) runs. Cumulative:
      the RRF pipeline uses ``dataclasses.replace`` to overwrite this
      with the fused score; downstream ``rerank`` then overwrites it
      again with the BgeReranker score.
    """

    chunk_id: uuid.UUID
    material_id: uuid.UUID
    ordinal: int
    content_md: str
    distance: float | None = None  # cosine distance for ANN; None for keyword
    bm25_score: float | None = None  # raw BM25 score; None for ANN-only
    rrf_score: float = 0.0  # RRF fused score; 0.0 until rrf_fuse runs
    rerank_score: float | None = None  # BgeReranker score; None pre-rerank


class MaterialRepository(Protocol):
    async def add(self, material: Material) -> None: ...
    async def get(self, material_id: uuid.UUID) -> Material | None: ...
    async def update(self, material: Material) -> None: ...
    async def delete(self, material_id: uuid.UUID) -> None: ...
    async def list_in_directory(self, directory_id: uuid.UUID) -> list[Material]: ...
    async def search_by_keyword(self, keyword: str, limit: int = 20) -> list[Material]: ...
    async def search_with_filters(
        self,
        *,
        directory_id: uuid.UUID | None = None,
        status: str | None = None,
        keyword: str | None = None,
        tags: list[str] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Material]: ...
    async def find_by_name_in_directory(
        self, directory_id: uuid.UUID | None, name: str
    ) -> Material | None: ...
    async def add_chunk(self, chunk: MaterialChunk) -> None: ...
    async def get_chunks(
        self, material_id: uuid.UUID, limit: int = 200, offset: int = 0
    ) -> list[MaterialChunk]: ...
    async def chunk_count(self, material_id: uuid.UUID) -> int: ...
    async def search_chunks_by_vector(
        self,
        query_vec: list[float],
        *,
        material_ids: list[uuid.UUID] | None = None,
        limit: int = 10,
    ) -> list[RetrievedChunk]:
        """ANN: pgvector cosine_distance, ranked ascending. ``material_ids``
        scopes the search to the task's ``selected_material_ids`` (or any
        subset); pass ``None`` to search across all READY materials.

        The query_vec dimension must match the column dimension (1024 for
        bge-m3). The retriever node is responsible for producing a
        correctly-sized vector via the configured Embedder."""
        ...


class DirectoryRepository(Protocol):
    async def add(self, directory: Directory) -> None: ...
    async def get(self, directory_id: uuid.UUID) -> Directory | None: ...
    async def list_tree(self) -> list[Directory]: ...


__all__ = ["MaterialRepository", "DirectoryRepository", "RetrievedChunk"]