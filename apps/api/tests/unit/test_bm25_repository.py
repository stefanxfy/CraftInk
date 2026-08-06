"""Unit tests for the Phase B BM25 inverted-index helpers on
``MaterialRepositoryImpl``: ``add_bm25_terms`` and ``search_bm25``.

We exercise them against a real SQLite in-memory database (via aiosqlite)
so the SQLAlchemy ``pg_insert.on_conflict_do_nothing`` + raw SQL
``UPDATE word_dictionary SET df = df + 1`` + ``JOIN ... ORDER BY`` paths
are all tested end-to-end. PG-specific ``pg_insert`` semantics are close
enough to SQLite's ``INSERT OR IGNORE`` for the test path; if PG-only
quirks appear (e.g. ``ON CONFLICT`` semantics), the integration test
suite catches them.

The repo uses ``material_chunks.token_count`` and joins back to
``material_chunks`` from ``bm25_terms`` — we materialise a minimal schema
including that table (without the pgvector ``material_embeddings``).
"""
from __future__ import annotations

import uuid
from collections import Counter

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl


@pytest.fixture
async def session():
    import re

    from sqlalchemy import event

    from app.infrastructure.db.models import SQLModel

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    # SQLite lacks ``ANY(:array)`` (a PostgreSQL operator). The production
    # code in ``MaterialRepositoryImpl.add_bm25_terms`` and ``search_bm25``
    # uses ``WHERE col = ANY(:words)`` because we run on Postgres. For unit
    # tests on sqlite, we rewrite the raw SQL at execute time: any
    # ``ANY(?)`` becomes ``IN (?, ?, ...)`` with one ``?`` per value. This
    # stays invisible to the production code path (Postgres never sees
    # this listener) and catches the same SQL surface area.
    _any_pattern = re.compile(r"=\s*ANY\(\?\)", re.IGNORECASE)

    @event.listens_for(engine.sync_engine, "before_cursor_execute", retval=True)
    def _rewrite_any(conn, cursor, statement, parameters, context, executemany):
        if not _any_pattern.search(statement):
            return statement, parameters
        # SQLAlchemy hands us ``parameters`` as a tuple where one slot is
        # the array we passed. Expand that single array into N positional
        # params and rewrite the SQL to use N ``?`` placeholders.
        params_list = list(parameters) if isinstance(parameters, tuple) else [parameters]
        array_idx, array_value = next(
            ((i, v) for i, v in enumerate(params_list) if isinstance(v, (list, tuple))),
            (-1, None),
        )
        if array_idx < 0 or not array_value:
            return statement, parameters
        placeholders = ",".join("?" for _ in array_value)
        new_statement = _any_pattern.sub(f"IN ({placeholders})", statement, count=1)
        # Replace the array slot with its expanded elements; preserve
        # any other positional params around it.
        before = params_list[:array_idx]
        after = params_list[array_idx + 1 :]
        new_params = tuple(before) + tuple(array_value) + tuple(after)
        return new_statement, new_params

    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


async def _seed_chunk(
    session: AsyncSession,
    *,
    material_id: uuid.UUID,
    content: str,
    ordinal: int,
    token_count: int,
    material_status: str = "READY",
) -> uuid.UUID:
    """Insert a minimal ``materials`` + ``material_chunks`` row pair
    (FK target for bm25_terms) and return the chunk id. We bypass the
    repo's ``add``/``add_chunk`` because we need arbitrary token_count
    for the BM25 average-length stat.

    Production ``search_bm25`` JOINs ``bm25_terms → material_chunks →
    materials`` and filters by ``materials.status != ARCHIVED`` (R-archive,
    mirrors the dense path). So the fixture must seed a matching
    ``materials`` row, otherwise the JOIN yields 0 hits — see the regression
    that surfaced when the archive filter was added: tests that only
    seeded ``material_chunks`` silently started returning ``[]`` because
    the new JOIN had no parent row to land on.
    """
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    from app.infrastructure.db.models import MaterialChunkORM, MaterialORM

    mat_stmt = sqlite_insert(MaterialORM).values(
        id=material_id,
        name=f"test-material-{material_id}",
        material_type="text",
        directory_id=None,
        status=material_status,
        tags=[],
        source_task_id=None,
        import_error=None,
        retry_count=0,
        payload_cache=None,
    ).on_conflict_do_nothing(index_elements=["id"])
    await session.execute(mat_stmt)

    chunk_id = uuid.uuid4()
    # SQLite doesn't expose ``UUID(as_uuid=True)`` as a primary-key native
    # type, but SQLAlchemy will coerce on insert.
    stmt = sqlite_insert(MaterialChunkORM).values(
        id=chunk_id,
        material_id=material_id,
        ordinal=ordinal,
        content_md=content,
        token_count=token_count,
        chunk_metadata={},
    )
    await session.execute(stmt)
    await session.flush()
    return chunk_id


# --------------------------------------------------------------------------
# add_bm25_terms
# --------------------------------------------------------------------------


async def test_add_bm25_terms_first_time_writes_df_one(session):
    repo = MaterialRepositoryImpl(session)
    material_id = uuid.uuid4()
    chunk_id = await _seed_chunk(
        session, material_id=material_id, content="hello", ordinal=1, token_count=10
    )
    n = await repo.add_bm25_terms(chunk_id, ["hello", "hello", "world"])
    await session.commit()
    # Two unique terms persisted.
    assert n == 2

    rows = (
        await session.execute(
            __select_words_for_text(["hello", "world"])
        )
    ).all()
    df_by_word = {row.word_text: row.df for row in rows}
    assert df_by_word == {"hello": 1, "world": 1}


async def test_add_bm25_terms_bumps_df_on_subsequent_chunks(session):
    repo = MaterialRepositoryImpl(session)
    material_id = uuid.uuid4()
    chunk1 = await _seed_chunk(
        session, material_id=material_id, content="x", ordinal=1, token_count=5
    )
    chunk2 = await _seed_chunk(
        session, material_id=material_id, content="y", ordinal=2, token_count=5
    )
    chunk3 = await _seed_chunk(
        session, material_id=material_id, content="z", ordinal=3, token_count=5
    )
    # Word "foo" appears in all three chunks; "bar" in one.
    await repo.add_bm25_terms(chunk1, ["foo"])
    await repo.add_bm25_terms(chunk2, ["foo"])
    await repo.add_bm25_terms(chunk3, ["foo", "bar"])
    await session.commit()

    rows = (
        await session.execute(
            __select_words_for_text(["foo", "bar"])
        )
    ).all()
    df = {r.word_text: r.df for r in rows}
    assert df == {"foo": 3, "bar": 1}


async def test_add_bm25_terms_dedupes_repeated_tokens_in_one_call(session):
    """``Counter(['a','a','a'])`` should yield tf=3, df=1 (not df=3)."""
    repo = MaterialRepositoryImpl(session)
    chunk_id = await _seed_chunk(
        session,
        material_id=uuid.uuid4(),
        content="x",
        ordinal=1,
        token_count=3,
    )
    n = await repo.add_bm25_terms(chunk_id, ["a", "a", "a"])
    await session.commit()
    assert n == 1

    rows = (
        await session.execute(__select_words_for_text(["a"]))
    ).all()
    assert rows[0].df == 1

    # bm25 row stores tf=3
    from sqlalchemy import select

    from app.infrastructure.db.models import BM25TermORM, WordDictionaryORM

    word_id = rows[0].word_id
    bm25 = (
        await session.execute(
            select(BM25TermORM.tf).where(BM25TermORM.chunk_id == chunk_id)
        )
    ).scalar_one()
    assert bm25 == 3
    # silence unused warning
    del WordDictionaryORM


async def test_add_bm25_terms_empty_returns_zero(session):
    """``add_bm25_terms`` short-circuits on an empty token list. Whitespace
    tokens are the caller's responsibility — jieba's ``lcut_for_search``
    filters them before this method is called."""
    repo = MaterialRepositoryImpl(session)
    chunk_id = await _seed_chunk(
        session, material_id=uuid.uuid4(), content="x", ordinal=1, token_count=1
    )
    assert await repo.add_bm25_terms(chunk_id, []) == 0


# --------------------------------------------------------------------------
# search_bm25
# --------------------------------------------------------------------------


async def test_search_bm25_returns_chunk_with_score(session):
    """A word appearing in 2+ chunks passes the df<2 stop-word filter
    and is returned by ``search_bm25``."""
    repo = MaterialRepositoryImpl(session)
    material_id = uuid.uuid4()
    chunk1 = await _seed_chunk(
        session,
        material_id=material_id,
        content="quantum computing research",
        ordinal=1,
        token_count=100,
    )
    chunk2 = await _seed_chunk(
        session,
        material_id=material_id,
        content="quantum physics primer",
        ordinal=2,
        token_count=50,
    )
    # "quantum" in both chunks → df=2 after the atomic upsert.
    await repo.add_bm25_terms(chunk1, ["quantum", "computing"])
    await repo.add_bm25_terms(chunk2, ["quantum", "physics"])
    await session.commit()

    out = await repo.search_bm25(["quantum"])
    assert len(out) == 2
    # Both chunks hit; the higher-tf one ranks first (chunk1 has tf=1,
    # chunk2 has tf=1 — tied; assert presence rather than order here).
    chunk_ids = {rc.chunk_id for rc in out}
    assert chunk_ids == {chunk1, chunk2}
    for rc in out:
        assert rc.material_id == material_id
        # BM25 score lives in ``bm25_score`` (its semantic home) — NOT in
        # ``distance``, which is reserved for cosine distance from the dense
        # ANN path. Previously we stuffed BM25 into ``distance`` as
        # ``1/(1+score)`` to give the RRF fusion a positive value, but that
        # broke per-path stats: ``_summarise_stats`` could not tell BM25-only
        # chunks apart from dense-only ones because both had ``distance``
        # set → ``bm25_recall_count`` silently reported 0.
        assert rc.bm25_score is not None
        assert rc.bm25_score > 0.0
        assert rc.distance is None  # cosine distance is a dense-only concept


async def test_search_bm25_excludes_rare_words_with_df_lt_2(session):
    """Stop-word / rare filter: words appearing in only one chunk are
    filtered out at query time. A single occurrence of "obscure" gets df=1,
    so a query for it should return nothing."""
    repo = MaterialRepositoryImpl(session)
    mid = uuid.uuid4()
    cid = await _seed_chunk(
        session, material_id=mid, content="x", ordinal=1, token_count=10
    )
    await repo.add_bm25_terms(cid, ["obscure"])
    await session.commit()

    out = await repo.search_bm25(["obscure"])
    assert out == []


async def test_search_bm25_ranks_by_term_frequency(session):
    """Two chunks both contain "alpha"; the one with tf=3 should outrank
    the one with tf=1 (length-normalised BM25)."""
    repo = MaterialRepositoryImpl(session)
    mid = uuid.uuid4()
    short = await _seed_chunk(
        session, material_id=mid, content="a", ordinal=1, token_count=10
    )
    long_ = await _seed_chunk(
        session, material_id=mid, content="b", ordinal=2, token_count=10
    )
    # "common" appears in both → df=2 (passes stop-word filter).
    # We need a second word to give "alpha" df=2 as well.
    await repo.add_bm25_terms(short, ["alpha", "common"])
    await repo.add_bm25_terms(long_, ["alpha", "alpha", "alpha", "common"])
    await session.commit()

    out = await repo.search_bm25(["alpha"])
    # Two candidate chunks, both have "alpha" with df>=2.
    assert len(out) == 2
    # Higher tf wins (long_ has tf=3 vs short has tf=1).
    assert out[0].chunk_id == long_
    assert out[1].chunk_id == short


async def test_search_bm25_respects_material_scope(session):
    """When ``material_ids`` is provided, only those chunks are scored."""
    repo = MaterialRepositoryImpl(session)
    mid_a = uuid.uuid4()
    mid_b = uuid.uuid4()
    a1 = await _seed_chunk(
        session, material_id=mid_a, content="a", ordinal=1, token_count=5
    )
    b1 = await _seed_chunk(
        session, material_id=mid_b, content="b", ordinal=1, token_count=5
    )
    # "scope" in both → df=2 (passes stop-word filter).
    await repo.add_bm25_terms(a1, ["scope", "scope"])
    await repo.add_bm25_terms(b1, ["scope"])
    await session.commit()

    only_a = await repo.search_bm25(["scope"], material_ids=[mid_a])
    assert len(only_a) == 1
    assert only_a[0].chunk_id == a1

    only_b = await repo.search_bm25(["scope"], material_ids=[mid_b])
    assert len(only_b) == 1
    assert only_b[0].chunk_id == b1

    all_ = await repo.search_bm25(["scope"])
    assert {r.chunk_id for r in all_} == {a1, b1}


async def test_search_bm25_unknown_word_returns_empty(session):
    """Querying for a word that has never been indexed yields no results
    without raising."""
    repo = MaterialRepositoryImpl(session)
    out = await repo.search_bm25(["unseen-token"])
    assert out == []


async def test_search_bm25_empty_query_returns_empty(session):
    repo = MaterialRepositoryImpl(session)
    assert await repo.search_bm25([]) == []
    assert await repo.search_bm25(["", " ", "\n"]) == []


async def test_delete_chunks_decrements_df(session):
    """H1: deleting a material's chunks decrements ``word_dictionary.df``
    by each deleted word's chunk contribution, dropping orphans whose df
    hits 0. Without this, reimport (delete + re-add) inflates df every run
    and depresses IDF — the bug this test pins down.

    Note: the bm25_terms FK CASCADE-clear is exercised in
    ``test_reimport.py`` (which runs with ``PRAGMA foreign_keys=ON``);
    df accounting is application-level and FK-independent, so it is the
    right thing to assert here on a default-FK SQLite session."""
    repo = MaterialRepositoryImpl(session)
    target_mid = uuid.uuid4()
    other_mid = uuid.uuid4()
    c_target = await _seed_chunk(
        session, material_id=target_mid, content="a", ordinal=1, token_count=10
    )
    c_other = await _seed_chunk(
        session, material_id=other_mid, content="b", ordinal=1, token_count=10
    )
    # "shared" in both materials (df=2); "only_target" only in target (df=1).
    await repo.add_bm25_terms(c_target, ["shared", "only_target"])
    await repo.add_bm25_terms(c_other, ["shared"])
    await session.commit()

    df_before = {
        r.word_text: r.df
        for r in (
            await session.execute(__select_words_for_text(["shared", "only_target"]))
        ).all()
    }
    assert df_before == {"shared": 2, "only_target": 1}

    deleted = await repo.delete_chunks_for_material(target_mid)
    assert deleted == 1
    await session.commit()

    # H1: df decremented. "only_target" (df 1→0) removed as an orphan;
    # "shared" (2→1) kept — still referenced by the other material.
    df_after = {
        r.word_text: r.df
        for r in (
            await session.execute(__select_words_for_text(["shared", "only_target"]))
        ).all()
    }
    assert df_after == {"shared": 1}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def __select_words_for_text(words: list[str]):
    """Build a select() against WordDictionaryORM scoped to the given
    word_texts — extracted as a small helper so the assertion blocks
    above stay readable."""
    from sqlalchemy import select

    from app.infrastructure.db.models import WordDictionaryORM

    return select(
        WordDictionaryORM.word_text, WordDictionaryORM.df, WordDictionaryORM.word_id
    ).where(WordDictionaryORM.word_text.in_(words))


# silence unused import warning if any branch is skipped
_ = Counter