"""Knowledge base persistence adapter (US3).

Implements MaterialRepository port + DirectoryRepository port. Note that
`Material` entity stores `import_error` (jsonb) + `retry_count` per the recent
change (see data-model.md §2.7) and `payload_cache` (jsonb) so retry can
re-derive the original payload without re-fetching from the client.
"""
from __future__ import annotations

import uuid
from collections import Counter
from typing import Iterable

from pgvector.sqlalchemy import Vector
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.application.ports.material_repository import RetrievedChunk
from app.domain.knowledge.material import Directory, Material, MaterialChunk, MaterialStatus
from app.infrastructure.db.models import (
    BM25TermORM,
    DirectoryORM,
    MaterialChunkORM,
    MaterialEmbeddingORM,
    MaterialORM,
    WordDictionaryORM,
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

    async def delete(
        self,
        material_id: uuid.UUID,
        *,
        require_status: MaterialStatus | None = None,
    ) -> bool:
        """物理删除素材。

        顺序:
          1. ``delete_chunks_for_material(material_id)`` — 触发 FK CASCADE
             清空 ``material_embeddings`` + ``bm25_terms``,并维护
             ``word_dictionary.df``(per §4.3.5)。
          2. ``DELETE FROM materials WHERE id = ...`` —
             ``material_chunks`` 已空,不再撞 ``material_chunks.material_id``
             的 NO ACTION FK(migration 0002 缺 ondelete)。

        :param require_status: 若给定,要求素材当前 status 等于此值,否则
            抛 ``ValueError``(HTTP 路由用 ARCHIVED 防误删 READY)。
            传 ``None`` 时不校验 status — ``transfer_article.py`` 重命名
            分支靠这条不校验的契约工作。
        :return: ``True`` if deleted, ``False`` if material not found.
        :raises ValueError: status 不等于 ``require_status``(当 ``require_status`` 非 None)。
        """
        material = await self.get(material_id)
        if material is None:
            return False
        if require_status is not None and material.status != require_status:
            raise ValueError(
                f"Material {material_id} status={material.status} "
                f"cannot be deleted; required status={require_status}"
            )
        await self.delete_chunks_for_material(material_id)
        await self._session.execute(
            delete(MaterialORM).where(MaterialORM.id == material_id)
        )
        await self._session.flush()
        return True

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
            chunk_metadata=chunk.chunk_metadata,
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
            chunk_metadata=row.chunk_metadata or {},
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

        ``query_vec`` must match the column dimension (1024 for bge-m3).
        The retriever node owns producing a vector of the right size via
        the configured Embedder. Scope by ``material_ids`` when the task
        pinned specific materials (``selected_material_ids``); pass
        ``None`` to search the whole READY corpus.

        Phase B cutover: searches the new 1024-dim ``embedding_v1024``
        column. The legacy 256-dim column is left NULL by
        ``ImportMaterialHandler._persist_embedding`` and is dropped in
        migration 0027 once the corpus is fully back-filled. See
        docs/knowledge-base-rag-tech-selection.md §4.4.1.

        Ordering: ascending cosine distance (lower = more similar). We
        do not impose a similarity floor — the retriever node decides how
        many chunks it wants and whether to filter by score.

        Note: ``material_embeddings`` only carries ``chunk_id`` (FK →
        ``material_chunks.id``); ``material_id`` lives on ``material_chunks``.
        When scoping by ``material_ids`` we therefore JOIN through
        ``material_chunks`` and filter there. SQL planner can push the
        predicate past the JOIN and still use the HNSW index on
        ``material_embeddings.embedding_v1024``.
        """
        chunk_alias = aliased(MaterialChunkORM)

        dist = MaterialEmbeddingORM.embedding_v1024.cosine_distance(query_vec).label("dist")
        stmt = (
            select(
                MaterialEmbeddingORM.chunk_id,
                MaterialEmbeddingORM.id,
                dist,
            )
            .join(chunk_alias, chunk_alias.id == MaterialEmbeddingORM.chunk_id)
            .join(MaterialORM, MaterialORM.id == chunk_alias.material_id)
            # Archived materials are excluded from retrieval (R-archive).
            # State machine: ``Material.archive()`` transitions to ARCHIVED,
            # a terminal state with no outgoing transition (per domain
            # material.py §MATERIAL_TRANSITIONS). Re-import already
            # skipped archived rows; this closes the same gap on the
            # retrieval SQL path so an archived chunk never reaches the
            # generator's context. Reversible — flipping status back to
            # READY restores recall on the next query, no index rebuild.
            .where(MaterialORM.status != MaterialStatus.ARCHIVED)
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

    # ------------------------------------------------------------------
    # Phase B reimport helpers — cascade-delete chunks/embeddings/bm25
    # ------------------------------------------------------------------

    async def delete_chunks_for_material(self, material_id: uuid.UUID) -> int:
        """Delete all chunks for ``material_id`` and maintain ``word_dictionary.df``.

        FK cascade removes the chunks' embeddings and bm25_terms rows, but
        ``word_dictionary.df`` is application-maintained (per §4.3.5) — the
        cascade cannot decrement it. Before deleting the chunks we compute
        each affected word's chunk-count contribution within this material
        and decrement ``df`` by exactly that amount, then drop any word
        whose ``df`` reaches 0 (orphaned — no chunk references it anymore).

        This is the inverse of ``add_bm25_terms``'s ``df += 1`` per chunk.
        Without it, reimport (delete + re-add) would monotonically inflate
        ``df`` and depress IDF on every run (audit finding H1). The
        ``WordDictionaryORM`` docstring already promised this maintenance —
        this is the implementation that was missing.

        Order matters for FK safety:
          1. collect chunk_ids
          2. compute per-word chunk contribution (while bm25 rows exist)
          3. ``df -= contribution`` for each affected word
          4. delete chunks → FK CASCADE clears embeddings + bm25_terms
          5. delete words whose df reached 0 (now unreferenced, safe)

        All steps run in the caller's transaction, so a failure between
        the df decrement and the chunk delete rolls back atomically.

        Returns the number of chunks deleted.
        """
        # 1. Collect this material's chunk ids (empty → nothing to do).
        chunk_ids = (
            await self._session.execute(
                select(MaterialChunkORM.id).where(
                    MaterialChunkORM.material_id == material_id
                )
            )
        ).scalars().all()
        if not chunk_ids:
            return 0

        # 2. Per-word chunk contribution within these chunks. bm25_terms PK
        #    is (word_id, chunk_id), so one row == one (word, chunk) pair;
        #    count(*) grouped by word_id is exactly the number of chunks
        #    being deleted that contain that word.
        contrib_rows = (
            await self._session.execute(
                select(BM25TermORM.word_id, func.count().label("cnt"))
                .where(BM25TermORM.chunk_id.in_(chunk_ids))
                .group_by(BM25TermORM.word_id)
            )
        ).all()

        # 3. Decrement df by each word's contribution. One UPDATE per word
        #    keeps the ``df - cnt`` expression portable and readable; a
        #    material's chunk count is small (≤ hundreds) so the loop cost
        #    is negligible vs. a single reimport's embed work.
        for word_id, cnt in contrib_rows:
            await self._session.execute(
                update(WordDictionaryORM)
                .where(WordDictionaryORM.word_id == word_id)
                .values(df=WordDictionaryORM.df - cnt)
            )

        # 4. Delete the chunks — FK ON DELETE CASCADE clears their
        #    material_embeddings + bm25_terms rows.
        result = await self._session.execute(
            delete(MaterialChunkORM)
            .where(MaterialChunkORM.material_id == material_id)
            .returning(MaterialChunkORM.id)
        )
        deleted = result.scalars().all()

        # 5. Drop words whose df reached 0 (or clamps negative from a past
        #    accounting bug). After step 4 their bm25 rows are gone, so no
        #    FK references remain — safe to delete. A word that also
        #    appears in *other* materials keeps df > 0 and survives.
        if contrib_rows:
            await self._session.execute(
                delete(WordDictionaryORM).where(WordDictionaryORM.df <= 0)
            )

        await self._session.flush()
        return len(deleted)

    # ------------------------------------------------------------------
    # BM25 inverted index (Phase B) — see docs/knowledge-base-rag-tech-selection.md §4.3.4
    # ------------------------------------------------------------------

    async def add_bm25_terms(
        self,
        chunk_id: uuid.UUID,
        tokens: Iterable[str],
    ) -> int:
        """Persist BM25 terms for one chunk and maintain ``word_dictionary.df``.

        ``tokens`` is a counter-like iterable (any iterable of (token, count)).
        Implementation:
          1. For each unique token, INSERT into ``word_dictionary`` if missing
             (ON CONFLICT DO NOTHING) and bump ``df`` for any chunk that
             contains it.
          2. INSERT into ``bm25_terms`` (word_id, chunk_id, tf).

        We bump df inside the same transaction so a partial failure rolls
        back atomically (per §4.3.5: explicit application-level maintenance,
        not PG triggers).

        Returns the number of unique terms written.
        """
        # Coerce ``tokens`` to a Counter so duplicate tokens are summed.
        if isinstance(tokens, Counter):
            tf_counts = tokens
        elif isinstance(tokens, dict):
            tf_counts = Counter(tokens)
        else:
            tf_counts = Counter(tokens)
        if not tf_counts:
            return 0

        # 1. Atomic upsert with df increment: new rows start at df=1,
        # existing rows bump df += 1. This preserves the semantic that
        # ``df`` counts how many chunks contain the word (per §4.3.4).
        # The previous INSERT-then-UPDATE pattern double-counted new
        # words (df=2 after the first chunk); fixed here.
        unique_words = list(tf_counts.keys())
        stmt_insert = pg_insert(WordDictionaryORM).values(
            [{"word_text": w, "df": 1} for w in unique_words]
        )
        stmt_insert = stmt_insert.on_conflict_do_update(
            index_elements=["word_text"],
            set_={"df": WordDictionaryORM.df + 1},
        )
        await self._session.execute(stmt_insert)

        # 2. Look up word_id for each unique word and insert bm25 rows.
        word_id_stmt = select(WordDictionaryORM.word_id, WordDictionaryORM.word_text).where(
            WordDictionaryORM.word_text.in_(unique_words)
        )
        rows = (await self._session.execute(word_id_stmt)).all()
        word_id_by_text = {r.word_text: r.word_id for r in rows}

        bm25_rows = [
            {
                "word_id": word_id_by_text[t],
                "chunk_id": chunk_id,
                "tf": int(tf),
            }
            for t, tf in tf_counts.items()
            if t in word_id_by_text
        ]
        if bm25_rows:
            stmt_bm25 = pg_insert(BM25TermORM).values(bm25_rows)
            stmt_bm25 = stmt_bm25.on_conflict_do_nothing(
                index_elements=["word_id", "chunk_id"]
            )
            await self._session.execute(stmt_bm25)
        await self._session.flush()
        return len(bm25_rows)

    async def search_bm25(
        self,
        query_tokens: Iterable[str],
        *,
        material_ids: list[uuid.UUID] | None = None,
        limit: int = 50,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> list[RetrievedChunk]:
        """BM25 score over chunks, scoped by ``material_ids``.

        Formula (§4.3.4):
            score(D, Q) = Σ IDF(qi) · (tf(qi, D) · (k1+1)) / (tf(qi, D) + k1·(1 - b + b·|D|/avgdl))
            IDF(qi)     = log((N - df(qi) + 0.5) / (df(qi) + 0.5) + 1)

        where ``N`` is the number of distinct chunks containing at least one
        query token (so the rare-word IDF is meaningful), ``avgdl`` is the
        average chunk length in tokens over the same set, and ``|D|`` is the
        chunk's token count. We cap at ``limit`` results, descending score.

        Stop-word filter: ``df < 2`` are dropped (per §4.3.5: extremely rare
        words inflate IDF and add noise).
        """
        unique_tokens = list({t for t in query_tokens if t})
        if not unique_tokens:
            return []

        chunk_alias = aliased(MaterialChunkORM)

        # 1. Find word_ids for the query tokens (skip unknown words).
        word_id_rows = (
            await self._session.execute(
                select(WordDictionaryORM.word_id, WordDictionaryORM.df).where(
                    WordDictionaryORM.word_text.in_(unique_tokens),
                    WordDictionaryORM.df >= 2,  # stop-word / rare filter
                )
            )
        ).all()
        if not word_id_rows:
            return []
        word_ids = [r.word_id for r in word_id_rows]
        df_map = {r.word_id: r.df for r in word_id_rows}
        # N is computed from the candidate rows below — see comment there.

        # 2. Pull (chunk_id, tf, material_id) for the matching bm25 rows.
        stmt = (
            select(
                BM25TermORM.chunk_id,
                BM25TermORM.word_id,
                BM25TermORM.tf,
                chunk_alias.material_id,
                chunk_alias.ordinal,
                chunk_alias.content_md,
                chunk_alias.token_count,
            )
            .join(chunk_alias, chunk_alias.id == BM25TermORM.chunk_id)
            # Mirror the dense-path filter (R-archive): archived materials
            # are excluded here too. See search_chunks_by_vector for the
            # rationale + state-machine reference.
            .join(MaterialORM, MaterialORM.id == chunk_alias.material_id)
            .where(
                BM25TermORM.word_id.in_(word_ids),
                MaterialORM.status != MaterialStatus.ARCHIVED,
            )
        )
        if material_ids:
            stmt = stmt.where(chunk_alias.material_id.in_(material_ids))
        rows = (await self._session.execute(stmt)).all()
        if not rows:
            return []

        # N = number of distinct chunks containing at least one query token
        # (per §4.3.4). The previous ``sum(df)`` over-counted chunks that
        # contained several query tokens, inflating N and every IDF with
        # it. Distinct candidate chunk_ids is the correct candidate-set
        # corpus size; reused for avgdl so we don't build the list twice.
        candidate_chunk_ids = {r.chunk_id for r in rows}
        N = len(candidate_chunk_ids)

        # 3. Aggregate scores per chunk.
        # Use raw SQL for avgdl since we need a single aggregate across the
        # candidate set only — easier than a Python roundtrip.
        avgdl_row = (
            await self._session.execute(
                select(func.avg(MaterialChunkORM.token_count)).where(
                    MaterialChunkORM.id.in_(candidate_chunk_ids)
                )
            )
        ).scalar_one()
        avgdl = float(avgdl_row or 1.0) or 1.0

        import math

        per_chunk: dict[uuid.UUID, dict] = {}
        for r in rows:
            entry = per_chunk.setdefault(
                r.chunk_id,
                {
                    "chunk_id": r.chunk_id,
                    "material_id": r.material_id,
                    "ordinal": r.ordinal,
                    "content_md": r.content_md,
                    "score": 0.0,
                },
            )
            tf = r.tf
            df = df_map.get(r.word_id, 1)
            # BM25 IDF (Robertson–Sparck Jones, BM25+ formulation):
            #   log((N - df + 0.5) / (df + 0.5) + 1)
            # Range [-1, log(N+1)]; the +1 inside ensures non-negative.
            idf = math.log((N - df + 0.5) / (df + 0.5) + 1.0)
            dl = float(r.token_count or 0)
            denom = tf + k1 * (1 - b + b * dl / avgdl)
            entry["score"] += idf * (tf * (k1 + 1)) / denom

        ordered = sorted(per_chunk.values(), key=lambda x: x["score"], reverse=True)
        out: list[RetrievedChunk] = []
        for entry in ordered[:limit]:
            out.append(
                RetrievedChunk(
                    chunk_id=entry["chunk_id"],
                    material_id=entry["material_id"],
                    ordinal=entry["ordinal"],
                    content_md=entry["content_md"],
                    # BM25 score goes in ``bm25_score`` (the semantic home),
                    # NOT in ``distance`` — that's reserved for cosine
                    # distance from the dense ANN path. We previously stuffed
                    # the score into ``distance`` as `1/(1+score)` which
                    # broke the route's per-path stats: `_summarise_stats`
                    # could not tell BM25-only chunks apart from dense-only
                    # ones because both had ``distance`` set. Result:
                    # ``bm25_recall_count`` silently reported 0 even when
                    # BM25 fired — a fail-soft lie, same shape as the rerank
                    # silent degrade (Phase C / R-archive follow-up).
                    bm25_score=float(entry["score"]),
                    distance=None,
                )
            )
        return out

    async def get_db_stats(self) -> dict[str, int]:
        """Phase B reimport observability — quick corpus counts."""
        chunk_count = (await self._session.execute(select(func.count(MaterialChunkORM.id)))).scalar_one()
        embed_count = (await self._session.execute(
            select(func.count(MaterialEmbeddingORM.id))
            .where(MaterialEmbeddingORM.embedding_v1024.is_not(None))
        )).scalar_one()
        bm25_count = (await self._session.execute(select(func.count(BM25TermORM.word_id)))).scalar_one()
        word_count = (await self._session.execute(select(func.count(WordDictionaryORM.word_id)))).scalar_one()
        return {
            "chunks": int(chunk_count or 0),
            "embeddings_v1024": int(embed_count or 0),
            "bm25_terms": int(bm25_count or 0),
            "word_dictionary": int(word_count or 0),
        }

    async def count_archived_materials(
        self,
        material_ids: list[uuid.UUID] | None = None,
    ) -> int:
        """Count ``ARCHIVED`` materials within ``material_ids`` (or whole
        corpus if ``None``).

        Drives the retrieval route's ``archived_materials_in_scope`` stat
        — the upper bound on how many candidates the R-archive SQL filter
        is excluding. Useful for operators to verify the archive behaviour
        is alive (e.g. after a corpus cleanup pass) without running a
        targeted query against each archived material. Cheap: single
        ``COUNT(*)`` on a small ``materials`` table with an indexed
        ``status`` column (see ``MaterialORM.status`` SAEnum index).
        """
        stmt = select(func.count(MaterialORM.id)).where(
            MaterialORM.status == MaterialStatus.ARCHIVED
        )
        if material_ids:
            stmt = stmt.where(MaterialORM.id.in_(material_ids))
        result = (await self._session.execute(stmt)).scalar_one()
        return int(result or 0)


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