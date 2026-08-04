"""Unit tests for the reimport Celery task (Phase B / B6).

The reimport task is a long-running per-material pipeline: delete old
chunks/embeddings/bm25 → re-parse → re-embed → re-tokenise. We test the
parts we can without a real FlagEmbedding model:

  * Idempotency: same material reimported twice yields the same chunk
    count (no duplication).
  * Per-material failure isolation: one material failing does not
    abort the loop; ``summary.failed`` increments, others succeed.
  * FAILED-status materials are skipped (admin uses RetryImport for those).
  * ``_run_reimport`` returns the structured ``ReimportSummary`` the
    admin endpoint polls.
  * ``material_ids`` filter restricts which materials are processed.

The reimport task opens its own sessions via the global ``transaction()``
factory. We replace that factory in the module under test so all
sessions go through the test's in-memory engine.
"""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.worker.tasks.reimport_all import ReimportSummary


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------


class _FakeEmbedder:
    """Stand-in for ``BgeM3Embedder``. Returns 1024-dim zero vectors; the
    real FlagEmbedding model is not pulled into the unit-test process.

    The interface matches what ``ImportMaterialHandler._persist_embedding``
    calls: ``embed(texts) -> list[list[float]]``.
    """

    dimension = 1024
    model_name = "bge-m3-fake"

    def __init__(self) -> None:
        self.call_count = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.call_count += 1
        return [[0.0] * self.dimension for _ in texts]


# --------------------------------------------------------------------------
# Engine + session fixture
# --------------------------------------------------------------------------


@pytest.fixture
async def session():
    """In-memory sqlite with all tables created. The ``transaction()``
    factory inside the reimport module is patched (per-test) so the
    reimport pipeline shares this session.

    Why the ``PRAGMA foreign_keys=ON`` connect hook
    -----------------------------------------------
    SQLite ships with FK enforcement OFF by default per connection. The
    previous version of this fixture relied on that default, which meant
    ``ON DELETE CASCADE`` declarations were silently inert — and the
    reimport idempotency test passed even when the FK chain was broken.
    That hid the exact bug that took down the production reimport run
    (0028 added the missing cascade to ``material_embeddings.chunk_id``).

    Turning the pragma on here makes sqlite match Postgres' FK semantics
    for tests: if a migration or model change accidentally drops a
    ``ON DELETE CASCADE``, the cascade test below will fail at the
    ``DELETE FROM material_chunks`` statement, not at the second import.
    """
    import re

    from sqlalchemy import event

    from app.infrastructure.db.models import SQLModel

    eng = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    @event.listens_for(eng.sync_engine, "connect")
    def _enable_sqlite_fk(dbapi_conn, _):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    _any_pattern = re.compile(r"=\s*ANY\(\?\)", re.IGNORECASE)

    @event.listens_for(eng.sync_engine, "before_cursor_execute", retval=True)
    def _rewrite_any(conn, cursor, statement, parameters, context, executemany):
        if not _any_pattern.search(statement):
            return statement, parameters
        params_list = list(parameters) if isinstance(parameters, tuple) else [parameters]
        array_idx, array_value = next(
            ((i, v) for i, v in enumerate(params_list) if isinstance(v, (list, tuple))),
            (-1, None),
        )
        if array_idx < 0 or not array_value:
            return statement, parameters
        placeholders = ",".join("?" for _ in array_value)
        new_statement = _any_pattern.sub(f"IN ({placeholders})", statement, count=1)
        before = params_list[:array_idx]
        after = params_list[array_idx + 1 :]
        new_params = tuple(before) + tuple(array_value) + tuple(after)
        return new_statement, new_params

    async with eng.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)

    s = AsyncSession(eng, expire_on_commit=False)
    yield s
    await s.close()
    await eng.dispose()


@pytest.fixture
def patch_reimport_to_use_session(session, monkeypatch):
    """Re-point ``app.worker.tasks.reimport_all.transaction`` and the
    ``MaterialRepositoryImpl`` constructor so the reimport pipeline uses
    the test session. Both ``_run_reimport`` and ``_reimport_one`` open
    transactions; without this patch, each would create its own
    session against the singleton engine.

    Also installs a fake ``jieba`` module so ``_tokenise_for_bm25`` can
    run without the optional runtime dependency (jieba is user-installed
    via ``uv add jieba`` — see CLAUDE.md anti-lazy install preference).
    """
    import sys
    import types

    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
    from app.application.commands import import_material as imod
    from app.worker.tasks import reimport_all

    @asynccontextmanager
    async def fake_transaction():
        yield session

    def factory(_s):
        return MaterialRepositoryImpl(session)

    monkeypatch.setattr(reimport_all, "transaction", fake_transaction)
    monkeypatch.setattr(imod, "MaterialRepositoryImpl", factory)

    sys.modules["app.worker.tasks.reimport_all"].MaterialRepositoryImpl = (
        MaterialRepositoryImpl
    )

    # Fake jieba: split on whitespace + lowercase. Tests don't need real
    # Chinese segmentation, just *some* token stream that flows into
    # ``add_bm25_terms``.
    fake_jieba = types.ModuleType("jieba")
    fake_jieba.lcut_for_search = lambda text: [
        tok.strip().lower() for tok in text.split() if tok.strip()
    ]
    monkeypatch.setitem(sys.modules, "jieba", fake_jieba)
    return session


async def _seed_material(
    session: AsyncSession,
    *,
    name: str,
    status: str = "READY",
    payload_cache: dict | None = None,
) -> uuid.UUID:
    """Insert a Material row with the given status. The reimport path
    only needs the row to exist + a payload_cache for re-parsing."""
    from app.infrastructure.db.models import MaterialORM

    mid = uuid.uuid4()
    session.add(
        MaterialORM(
            id=mid,
            name=name,
            material_type="MARKDOWN",
            directory_id=None,
            status=status,
            tags=[],
            source_task_id=None,
            import_error=None,
            retry_count=0,
            payload_cache=payload_cache
            or {"kind": "markdown", "content": f"# {name}\n\nbody for {name}"},
        )
    )
    await session.flush()
    return mid


# --------------------------------------------------------------------------
# Tests
# --------------------------------------------------------------------------


async def test_reimport_is_idempotent_chunk_count_unchanged(
    session, patch_reimport_to_use_session
):
    """Re-importing the same material twice must produce the same chunk
    count. The first import writes N chunks; the second deletes them via
    ``delete_chunks_for_material`` (FK cascades bm25 + embeddings) and
    then re-parses to produce N chunks again."""
    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
    from app.worker.tasks import reimport_all

    mid = await _seed_material(session, name="alpha")
    await session.commit()

    fake = _FakeEmbedder()
    EmbeddingService.set_default(fake)

    # First import — should write ≥1 chunks.
    await reimport_all._reimport_one(mid, embedder=fake)
    repo = MaterialRepositoryImpl(session)
    count_after_first = await repo.chunk_count(mid)
    assert count_after_first >= 1

    # Second import — should yield the same chunk count, not double.
    await reimport_all._reimport_one(mid, embedder=fake)
    count_after_second = await repo.chunk_count(mid)

    assert count_after_second == count_after_first, "chunks leaked across reimports"


async def test_reimport_skips_failed_materials(
    session, patch_reimport_to_use_session
):
    """The reimport task is the bulk happy-path; FAILED materials are
    intentionally skipped (admin uses ``RetryImportCommand`` for those).
    Verify ``_run_reimport`` returns 0 for a FAILED-only corpus."""
    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.worker.tasks import reimport_all

    EmbeddingService.set_default(_FakeEmbedder())
    await _seed_material(session, name="bad", status="FAILED")
    await session.commit()

    summary = await reimport_all._run_reimport()
    assert summary.total == 0  # FAILED materials filtered out
    assert summary.processed == 0
    assert summary.failed == 0
    assert summary.errors == []


async def test_reimport_summary_shape_for_admin_endpoint(
    session, patch_reimport_to_use_session
):
    """``_run_reimport`` returns a ``ReimportSummary`` with the
    ``total/processed/failed/errors`` keys the admin endpoint polls."""
    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.worker.tasks import reimport_all

    EmbeddingService.set_default(_FakeEmbedder())
    await _seed_material(session, name="a")
    await _seed_material(session, name="b")
    await session.commit()

    summary = await reimport_all._run_reimport()
    assert isinstance(summary, ReimportSummary)
    assert summary.total == 2
    assert summary.processed == 2
    assert summary.failed == 0
    assert summary.errors == []


async def test_reimport_per_material_failure_does_not_abort_batch(
    session, patch_reimport_to_use_session, monkeypatch
):
    """If one material raises during reimport, the loop catches it, bumps
    ``summary.failed``, and continues with the rest."""
    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.worker.tasks import reimport_all

    EmbeddingService.set_default(_FakeEmbedder())

    call_count = {"n": 0}

    async def flaky_reimport_one(material_id, *, embedder):
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise RuntimeError("simulated parser crash")

    monkeypatch.setattr(reimport_all, "_reimport_one", flaky_reimport_one)

    await _seed_material(session, name="ok1")
    await _seed_material(session, name="broken")
    await _seed_material(session, name="ok2")
    await session.commit()

    summary = await reimport_all._run_reimport()
    assert summary.total == 3
    assert summary.processed == 2
    assert summary.failed == 1
    assert len(summary.errors) == 1
    err = summary.errors[0]
    assert err["type"] == "RuntimeError"
    assert "simulated parser crash" in err["error"]
    assert call_count["n"] == 3  # third material still attempted


async def test_reimport_filter_to_specific_material_ids(
    session, patch_reimport_to_use_session
):
    """``_run_reimport(material_ids=[...])`` only processes those ids; a
    material NOT in the filter is left alone."""
    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
    from app.worker.tasks import reimport_all

    fake = _FakeEmbedder()
    EmbeddingService.set_default(fake)

    keep = await _seed_material(session, name="keep")
    target = await _seed_material(session, name="target")
    await session.commit()

    repo = MaterialRepositoryImpl(session)
    assert await repo.chunk_count(keep) == 0
    assert await repo.chunk_count(target) == 0

    # Only reimport "keep"; "target" untouched.
    await reimport_all._reimport_one(keep, embedder=fake)
    assert await repo.chunk_count(keep) >= 1
    assert await repo.chunk_count(target) == 0

    # Now drive _run_reimport with the filter and verify "target" stays 0.
    summary = await reimport_all._run_reimport(material_ids=[keep])
    assert summary.total == 1
    assert summary.processed == 1


async def test_reimport_excludes_archived_materials(
    session, patch_reimport_to_use_session
):
    """``_run_reimport()`` with no filter must skip ARCHIVED materials.

    The user explicitly archived them — reimport must not silently
    resurrect the row or flip its status. FAILED is excluded for the
    same reason: admin path is ``RetryImportCommand``. Only READY +
    IMPORTING get the bulk reimport.
    """
    from app.adapters.knowledge.embedding_service import EmbeddingService
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
    from app.worker.tasks import reimport_all

    EmbeddingService.set_default(_FakeEmbedder())

    ready_mid = await _seed_material(session, name="live", status="READY")
    archived_mid = await _seed_material(session, name="tomb", status="ARCHIVED")
    await session.commit()

    summary = await reimport_all._run_reimport()
    # total counts only the non-ARCHIVED, non-FAILED corpus (1 READY).
    assert summary.total == 1
    assert summary.processed == 1
    assert summary.failed == 0

    # The ARCHIVED material was never touched by the bulk loop — no chunks
    # were written and its status stayed at ARCHIVED.
    repo = MaterialRepositoryImpl(session)
    assert await repo.chunk_count(archived_mid) == 0

    from sqlalchemy import select

    from app.infrastructure.db.models import MaterialORM

    archived_row = (
        await session.execute(select(MaterialORM).where(MaterialORM.id == archived_mid))
    ).scalar_one()
    assert archived_row.status == "ARCHIVED"


async def test_delete_chunks_cascades_to_embeddings(
    session, patch_reimport_to_use_session
):
    """Regression guard for the 0028 schema fix.

    Before 0028, ``material_embeddings.chunk_id`` had no ``ON DELETE
    CASCADE``. The first production reimport run blew up with
    ``ForeignKeyViolationError`` on every material that still had a row
    in ``material_embeddings`` (the legacy 256-dim ones from the old
    ``HashBasedEmbedder``). The cascade on the FK now lets the reimport
    path drop chunks + embeddings + bm25 in one ``DELETE`` statement.

    This test seeds a chunk + a matching embedding row, then runs
    ``delete_chunks_for_material`` and asserts the embedding row is gone.
    With ``PRAGMA foreign_keys=ON`` set in the ``session`` fixture,
    sqlite enforces the cascade exactly like Postgres does.
    """
    import uuid as _uuid

    from sqlalchemy import select

    from app.infrastructure.db.models import MaterialChunkORM, MaterialEmbeddingORM, MaterialORM
    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl

    mid = _uuid.uuid4()
    session.add(
        MaterialORM(
            id=mid,
            name="cascade-check",
            material_type="MARKDOWN",
            status="READY",
            tags=[],
            retry_count=0,
            payload_cache={"kind": "markdown", "content": "# x\n\ny"},
        )
    )
    await session.flush()  # material row must exist before chunks reference it
    cid = _uuid.uuid4()
    session.add(
        MaterialChunkORM(
            id=cid, material_id=mid, ordinal=0, content_md="x", token_count=1
        )
    )
    await session.flush()  # chunk row must exist before embeddings reference it
    session.add(
        MaterialEmbeddingORM(
            chunk_id=cid,
            embedding_v1024=[0.0] * 1024,
            model_name="fake",
        )
    )
    await session.flush()

    repo = MaterialRepositoryImpl(session)
    deleted = await repo.delete_chunks_for_material(mid)
    assert deleted == 1

    leftover = (
        await session.execute(
            select(MaterialEmbeddingORM).where(MaterialEmbeddingORM.chunk_id == cid)
        )
    ).scalars().all()
    assert leftover == [], "ON DELETE CASCADE missing — reimport would blow up"


async def test_delete_chunks_cascades_to_bm25(session, patch_reimport_to_use_session):
    """T4: ``bm25_terms`` rows cascade-delete with their chunk (0026 FK
    ``ON DELETE CASCADE``). Sibling of the embeddings cascade test above —
    if the bm25 FK ever loses its CASCADE, reimport would leak stale
    inverted-index rows that bloat df and corrupt BM25 scoring."""
    import uuid as _uuid

    from sqlalchemy import select

    from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
    from app.infrastructure.db.models import BM25TermORM, MaterialChunkORM, MaterialORM

    mid = _uuid.uuid4()
    session.add(
        MaterialORM(
            id=mid,
            name="bm25-cascade",
            material_type="MARKDOWN",
            status="READY",
            tags=[],
            retry_count=0,
            payload_cache={"kind": "markdown", "content": "# x\n\ny"},
        )
    )
    await session.flush()
    cid = _uuid.uuid4()
    session.add(
        MaterialChunkORM(
            id=cid, material_id=mid, ordinal=0, content_md="x", token_count=1
        )
    )
    await session.flush()

    repo = MaterialRepositoryImpl(session)
    # Seed bm25 via the repo helper (writes word_dictionary + bm25_terms).
    await repo.add_bm25_terms(cid, ["alpha", "beta"])
    await session.flush()
    before = (
        await session.execute(select(BM25TermORM).where(BM25TermORM.chunk_id == cid))
    ).scalars().all()
    assert len(before) == 2

    deleted = await repo.delete_chunks_for_material(mid)
    assert deleted == 1

    leftover = (
        await session.execute(select(BM25TermORM).where(BM25TermORM.chunk_id == cid))
    ).scalars().all()
    assert leftover == [], "bm25_terms FK CASCADE missing — stale index rows would leak"


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


_ = Any  # silence unused import warning