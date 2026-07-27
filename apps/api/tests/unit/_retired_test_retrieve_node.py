"""Unit tests for the retrieve node (KnowledgeRetrieverNode, US5 / T113).

The keyword / trigram branch (`# 2.` in `retrieve()`) is **load-bearing for
SC-002** — when ANN misses an exact-ish match the keyword path catches it.

Two regressions this file locks down:

  1. `MaterialEmbeddingORM.material_id` AttributeError on the ANN branch
     when ``selected_material_ids`` is provided. (See test_knowledge_repository
     for the repo-level regression; this test exercises the full node.)

  2. The keyword branch was reaching for an undefined ``session`` name —
     a ``NameError`` that the broad ``try/except Exception: pass`` silently
     swallowed, leaving the retriever permanently degraded. The node must
     actually merge keyword hits into ``retrieved_chunks``.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.infrastructure.langgraph.nodes.retrieve import retrieve


class _FakeAsyncResult:
    """Async result stub that supports both .all() (CoreAsyncResult, used by
    select() ORM statements) and .fetchall() (AsyncConnection, used by
    text() SQL). The retrieve node mixes both shapes depending on path."""

    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def fetchall(self):
        return self._rows

    def scalars(self):
        return self

    def scalar_one_or_none(self):
        return self._rows[0] if self._rows else None


class _FakeSession:
    """Async session stub that records every (stmt, params) and pops a
    scripted list of rows in order. The retrieve node issues:

      execute #1: ANN select (cosine_distance)  → list of rows
      execute #2: chunk hydrate by chunk_id     → list of MaterialChunkORM
      execute #3: keyword / trigram search      → list of tuples
        (id, material_id, ordinal, content_md)
    """

    def __init__(self, *, scripted_rows: list):
        self._rows = list(scripted_rows)
        self.calls: list[tuple[Any, Any]] = []
        self.savepoints: list = []  # tracks begin_nested() returns

    async def execute(self, stmt, params=None):
        self.calls.append((stmt, params))
        return _FakeAsyncResult(self._rows.pop(0) if self._rows else [])

    async def flush(self) -> None:
        return None

    def add(self, obj) -> None:
        return None

    def begin_nested(self):
        """Return a no-op savepoint. Production code wraps the keyword
        SQL in a SAVEPOINT so a pg_trgm-missing failure doesn't poison
        the outer transaction. The test tracks commits/rollbacks via
        ``session.savepoints`` for assertions."""
        import asyncio

        sp = _FakeSavepoint()
        self.savepoints.append(sp)

        async def _resolve():
            return sp

        return asyncio.ensure_future(_resolve())


class _FakeSavepoint:
    def __init__(self):
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True


def _make_ctx(session: _FakeSession) -> SimpleNamespace:
    embedder = MagicMock()
    embedder.embed_one = MagicMock(return_value=[0.0] * 256)
    return SimpleNamespace(session=session, embedder=embedder)


# -------- regression: ANN path with material_ids does not crash --------


async def test_retrieve_with_selected_material_ids_does_not_raise():
    """``selected_material_ids`` flows through to ``search_chunks_by_vector``
    which builds ``MaterialEmbeddingORM.material_id.in_(...)``. That field
    doesn't exist on the ORM (material_id lives on material_chunks). The
    statement construction must not AttributeError."""
    session = _FakeSession(
        scripted_rows=[
            [],  # ANN select → empty
            [],  # chunk hydrate → empty
        ]
    )
    ctx = _make_ctx(session)
    state = {
        "topic": "python async",
        "use_knowledge_base": True,
        "selected_material_ids": [uuid.uuid4()],
    }
    # Must not raise.
    result = await retrieve(state, ctx=ctx)
    assert "retrieved_chunks" in result


# -------- regression: keyword branch actually contributes --------


async def test_retrieve_keyword_path_contributes_chunks():
    """When ANN returns empty but pg_trgm finds an exact-ish match in
    ``material_chunks``, the chunk must appear in ``retrieved_chunks``.

    Before the fix: the keyword branch referenced an undefined ``session``
    name, raising ``NameError``. The broad ``except Exception`` swallowed
    it, so the retriever always returned the empty ANN list.
    """
    keyword_chunk_id = uuid.uuid4()
    keyword_material_id = uuid.uuid4()
    keyword_rows = [
        (
            keyword_chunk_id,
            keyword_material_id,
            7,
            "exact python async match",
        )
    ]
    session = _FakeSession(
        scripted_rows=[
            [],            # ANN select → empty (execute #1)
            keyword_rows,  # keyword / trigram search (execute #2;
                            # chunk hydrate is skipped when chunk_ids == [])
        ]
    )
    ctx = _make_ctx(session)
    state = {
        "topic": "python async",
        "use_knowledge_base": True,
        "selected_material_ids": None,
    }
    result = await retrieve(state, ctx=ctx)
    chunks = result["retrieved_chunks"]
    assert len(chunks) == 1, (
        f"keyword path should contribute its hit; got {chunks!r}"
    )
    assert chunks[0].chunk_id == keyword_chunk_id
    assert chunks[0].material_id == keyword_material_id
    assert chunks[0].ordinal == 7
    assert chunks[0].content_md == "exact python async match"


async def test_retrieve_keyword_path_dedups_against_ann():
    """If both ANN and keyword return the same chunk_id, dedup keeps one."""
    shared_chunk_id = uuid.uuid4()
    shared_material_id = uuid.uuid4()
    # ANN returns the row; chunk hydrate returns the chunk ORM.
    ann_row = SimpleNamespace(chunk_id=shared_chunk_id, id=uuid.uuid4(), dist=0.1)
    chunk_orm = SimpleNamespace(
        id=shared_chunk_id,
        material_id=shared_material_id,
        ordinal=0,
        content_md="shared body",
    )
    keyword_rows = [
        (shared_chunk_id, shared_material_id, 0, "shared body"),
    ]
    session = _FakeSession(
        scripted_rows=[
            [ann_row],   # ANN select → 1 hit
            [chunk_orm], # chunk hydrate
            keyword_rows,
        ]
    )
    ctx = _make_ctx(session)
    state = {
        "topic": "anything",
        "use_knowledge_base": True,
        "selected_material_ids": None,
    }
    result = await retrieve(state, ctx=ctx)
    chunks = result["retrieved_chunks"]
    assert len(chunks) == 1, f"dedup failed; got {chunks!r}"
    assert chunks[0].chunk_id == shared_chunk_id


# -------- short-circuit paths --------


async def test_retrieve_returns_empty_when_kb_disabled():
    session = _FakeSession(scripted_rows=[])
    ctx = _make_ctx(session)
    state = {"topic": "x", "use_knowledge_base": False}
    result = await retrieve(state, ctx=ctx)
    assert result == {"retrieved_chunks": []}
    # No SQL fired at all.
    assert session.calls == []


async def test_retrieve_returns_empty_when_topic_blank():
    session = _FakeSession(scripted_rows=[])
    ctx = _make_ctx(session)
    state = {"topic": "   ", "use_knowledge_base": True}
    result = await retrieve(state, ctx=ctx)
    assert result == {"retrieved_chunks": []}
    assert session.calls == []


# -------- SAVEPOINT isolation: pg_trgm missing --------


class _SavepointFailingSession(_FakeSession):
    """Session that fails the first ``execute()`` of a TextualSelect
    (the keyword SQL — simulates ``pg_trgm`` extension missing) but lets
    other queries pass. Crucially, the outer transaction must remain
    usable — this is exactly the production regression: a failed keyword
    query aborted the outer transaction and the next graph node's SQL
    hit ``InFailedSQLTransactionError``."""

    def __init__(self):
        super().__init__(scripted_rows=[[]])  # ANN select returns empty
        self.keyword_attempted = False

    async def execute(self, stmt, params=None):
        # ``text()`` returns ``sqlalchemy.sql.elements.TextClause``;
        # ``select()`` returns ``Select`` (subclass of ``SelectBase``).
        # The keyword path is the only ``TextClause`` execute in this node.
        is_text = type(stmt).__name__ == "TextClause"
        self.calls.append((stmt, params))
        if is_text and not self.keyword_attempted:
            self.keyword_attempted = True
            raise RuntimeError(
                "(asyncpg.exceptions.UndefinedFunction) "
                "function similarity(unknown, unknown) does not exist"
            )
        if self._rows:
            return _FakeAsyncResult(self._rows.pop(0))
        return _FakeAsyncResult([])


async def test_retrieve_keyword_path_failure_does_not_poison_outer_txn():
    """When pg_trgm is missing the keyword SQL raises. The savepoint must
    roll back and the outer transaction must stay alive. ``retrieve()``
    must return ``retrieved_chunks=[]`` (ANN was empty, keyword failed)
    instead of propagating the error.

    Before the SAVEPOINT fix, this was an unhandled RuntimeError because
    ``await ctx.session.execute(...)`` blew up before the except could
    swallow it. With SAVEPOINT, the rollback happens inside the except
    block and the outer transaction stays usable — verified by the fact
    that ``retrieve()`` returns normally and ``session.savepoints[-1]``
    shows a rolled-back savepoint."""
    session = _SavepointFailingSession()
    ctx = _make_ctx(session)
    state = {
        "topic": "anything",
        "use_knowledge_base": True,
        "selected_material_ids": None,
    }
    # Must not raise.
    result = await retrieve(state, ctx=ctx)
    assert result["retrieved_chunks"] == []
    assert session.keyword_attempted, "keyword SQL must have been attempted"
    assert len(session.savepoints) == 1, "exactly one SAVEPOINT for keyword"
    sp = session.savepoints[0]
    assert sp.rolled_back, (
        "savepoint must be rolled back on keyword failure to keep the "
        "outer transaction usable"
    )
    assert not sp.committed, (
        "savepoint must NOT be committed when keyword SQL raises"
    )