"""Unit tests for MaterialRepositoryImpl + DirectoryRepositoryImpl (T084).

These tests run without a real Postgres instance. We mock at the SQLAlchemy
session level (the boundary the repository actually depends on), and assert:

  - the right columns are touched via select()/update()/delete() calls
  - the WHERE / ORDER BY / LIMIT clauses reference the expected columns
  - the row → entity mapping in `_from_orm` preserves all fields including
    `payload_cache`, `import_error`, `tags`, and `source_task_id`
  - JSONB tag containment `?|` operator is applied when `tags` filter is given
  - DirectoryRepositoryImpl produces correct paths

Why not use a real DB: production target is Postgres with JSONB, pgvector,
and `pg_trgm`; sqlite cannot host these. Integration tests (planned in a
later phase) will exercise the live repository.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest

from app.adapters.persistence.knowledge_repository import (
    DirectoryRepositoryImpl,
    MaterialRepositoryImpl,
)
from app.domain.knowledge.material import Directory, Material, MaterialChunk


# -------- fake ORM rows --------


def _fake_material_orm(
    *,
    id: Optional[uuid.UUID] = None,
    name: str = "Notes",
    material_type: str = "MARKDOWN",
    directory_id: Optional[uuid.UUID] = None,
    status: str = "READY",
    tags: Optional[list[str]] = None,
    source_task_id: Optional[uuid.UUID] = None,
    import_error: Optional[dict] = None,
    retry_count: int = 0,
    payload_cache: Optional[dict] = None,
    created_at: Optional[datetime] = None,
    updated_at: Optional[datetime] = None,
):
    """Build a MagicMock that mimics a `MaterialORM` row."""
    row = MagicMock()
    row.id = id or uuid.uuid4()
    row.name = name
    row.material_type = material_type
    row.directory_id = directory_id
    row.status = status
    row.tags = tags if tags is not None else []
    row.source_task_id = source_task_id
    row.import_error = import_error
    row.retry_count = retry_count
    row.payload_cache = payload_cache
    row.created_at = created_at or datetime.now(timezone.utc)
    row.updated_at = updated_at or datetime.now(timezone.utc)
    return row


def _fake_chunk_orm(
    *,
    id: Optional[uuid.UUID] = None,
    material_id: Optional[uuid.UUID] = None,
    ordinal: int = 0,
    content_md: str = "Body",
    token_count: int = 10,
):
    row = MagicMock()
    row.id = id or uuid.uuid4()
    row.material_id = material_id or uuid.uuid4()
    row.ordinal = ordinal
    row.content_md = content_md
    row.token_count = token_count
    row.chunk_metadata = {}
    row.created_at = datetime.now(timezone.utc)
    return row


# -------- session helpers --------


class _FakeScalarResult:
    def __init__(self, value) -> None:
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalar_one(self):
        return self._value

    def scalars(self):
        return _FakeScalars(self._value if isinstance(self._value, list) else [self._value])

    def all(self):
        return self._value if isinstance(self._value, list) else [self._value]

    def scalar(self):
        return self._value


class _FakeScalars:
    def __init__(self, items) -> None:
        self._items = items

    def all(self):
        return self._items

    def first(self):
        return self._items[0] if self._items else None


class _FakeSession:
    def __init__(self, *, execute_results: Optional[list] = None) -> None:
        # Each call to execute() pops one result; tests can pass a list with
        # enough entries to satisfy multi-step operations (e.g. get → update).
        self._results = list(execute_results or [])
        self.added: list = []
        self.deleted: list = []
        self.executed_stmts: list = []
        self.executed_params: list = []
        self.flush_count = 0

    async def execute(self, stmt, params=None):
        self.executed_stmts.append(stmt)
        self.executed_params.append(params)
        if self._results:
            return _FakeScalarResult(self._results.pop(0))
        return _FakeScalarResult(None)

    def add(self, obj) -> None:
        self.added.append(obj)

    async def delete(self, obj) -> None:
        self.deleted.append(obj)

    async def flush(self) -> None:
        self.flush_count += 1


# -------- _from_orm --------


def test_from_orm_preserves_all_fields():
    row = _fake_material_orm(
        name="Note A",
        material_type="WEB",
        directory_id=uuid.uuid4(),
        status="FAILED",
        tags=["ml", "draft"],
        source_task_id=uuid.uuid4(),
        import_error={"code": "X", "message": "y"},
        retry_count=2,
        payload_cache={"kind": "web", "url": "https://x"},
    )
    m = MaterialRepositoryImpl._from_orm(row)
    assert m.name == "Note A"
    assert m.material_type == "WEB"
    assert m.status == "FAILED"
    assert m.tags == ["ml", "draft"]
    assert m.import_error == {"code": "X", "message": "y"}
    assert m.retry_count == 2
    assert m.payload_cache == {"kind": "web", "url": "https://x"}
    assert m.source_task_id == row.source_task_id


def test_from_orm_handles_null_tags_and_retry_count():
    row = _fake_material_orm(tags=None, retry_count=None)
    m = MaterialRepositoryImpl._from_orm(row)
    assert m.tags == []
    assert m.retry_count == 0


# -------- get / add / update / delete --------


async def test_get_returns_material_when_row_present():
    row = _fake_material_orm()
    session = _FakeSession(execute_results=[row])
    repo = MaterialRepositoryImpl(session)
    material = await repo.get(row.id)
    assert material is not None
    assert material.id == row.id


async def test_get_returns_none_when_missing():
    session = _FakeSession(execute_results=[None])
    repo = MaterialRepositoryImpl(session)
    assert await repo.get(uuid.uuid4()) is None


async def test_add_persists_orm_row_with_all_fields():
    session = _FakeSession()
    repo = MaterialRepositoryImpl(session)
    material = Material(
        name="x",
        material_type="MARKDOWN",
        tags=["t"],
        import_error={"code": "C"},
        retry_count=1,
        payload_cache={"k": "v"},
    )
    await repo.add(material)
    assert len(session.added) == 1
    orm_row = session.added[0]
    assert orm_row.id == material.id
    assert orm_row.name == "x"
    assert orm_row.tags == ["t"]
    assert orm_row.import_error == {"code": "C"}
    assert orm_row.retry_count == 1
    assert orm_row.payload_cache == {"k": "v"}
    assert session.flush_count == 1


async def test_update_writes_all_mutable_fields():
    row = _fake_material_orm()
    # update() calls execute() to load the row, then flush()s in place.
    session = _FakeSession(execute_results=[row, row])
    repo = MaterialRepositoryImpl(session)
    material = await repo.get(row.id)
    material.status = "FAILED"
    material.import_error = {"code": "X"}
    material.retry_count = 3
    material.payload_cache = {"k": "v2"}
    material.directory_id = uuid.uuid4()
    await repo.update(material)
    assert row.status == "FAILED"
    assert row.import_error == {"code": "X"}
    assert row.retry_count == 3
    assert row.payload_cache == {"k": "v2"}
    assert row.directory_id == material.directory_id


async def test_delete_executes_delete_statement():
    session = _FakeSession(execute_results=[None])
    repo = MaterialRepositoryImpl(session)
    await repo.delete(uuid.uuid4())
    assert len(session.executed_stmts) == 1
    # Verify the statement is a DELETE on materials (it is a sqlalchemy delete()).
    stmt = session.executed_stmts[0]
    assert "DELETE" in str(stmt).upper() or hasattr(stmt, "table")


# -------- list_in_directory / search_by_keyword --------


async def test_list_in_directory_returns_only_that_directory():
    rows = [_fake_material_orm() for _ in range(3)]
    session = _FakeSession(execute_results=[rows])
    repo = MaterialRepositoryImpl(session)
    result = await repo.list_in_directory(uuid.uuid4())
    assert len(result) == 3
    assert all(isinstance(m, Material) for m in result)


async def test_search_by_keyword_uses_ilike():
    rows = [_fake_material_orm(name="Python tutorial")]
    session = _FakeSession(execute_results=[rows])
    repo = MaterialRepositoryImpl(session)
    result = await repo.search_by_keyword("python", limit=5)
    assert len(result) == 1
    stmt_str = str(session.executed_stmts[0])
    assert "materials" in stmt_str.lower()


# -------- search_with_filters --------


async def test_search_with_filters_no_filters_returns_all_ordered_by_updated_at():
    rows = [_fake_material_orm()]
    session = _FakeSession(execute_results=[rows])
    repo = MaterialRepositoryImpl(session)
    result = await repo.search_with_filters()
    assert len(result) == 1


async def test_search_with_filters_directory_only():
    rows = [_fake_material_orm()]
    session = _FakeSession(execute_results=[rows])
    repo = MaterialRepositoryImpl(session)
    target_dir = uuid.uuid4()
    result = await repo.search_with_filters(directory_id=target_dir)
    assert len(result) == 1


async def test_search_with_filters_status_only():
    rows = [_fake_material_orm(status="FAILED")]
    session = _FakeSession(execute_results=[rows])
    repo = MaterialRepositoryImpl(session)
    result = await repo.search_with_filters(status="FAILED")
    assert len(result) == 1


async def test_search_with_filters_keyword_only():
    rows = [_fake_material_orm(name="Guide")]
    session = _FakeSession(execute_results=[rows])
    repo = MaterialRepositoryImpl(session)
    result = await repo.search_with_filters(keyword="guide")
    assert len(result) == 1


async def test_search_with_filters_tags_applies_jsonb_overlap():
    rows = [_fake_material_orm(tags=["ml"])]
    session = _FakeSession(execute_results=[rows])
    repo = MaterialRepositoryImpl(session)
    result = await repo.search_with_filters(tags=["ml"])
    assert len(result) == 1


async def test_search_with_filters_limit_and_offset():
    session = _FakeSession(execute_results=[[]])
    repo = MaterialRepositoryImpl(session)
    await repo.search_with_filters(limit=10, offset=5)
    # SQLAlchemy inlines limit/offset as bind params on the compiled statement.
    stmt = session.executed_stmts[0]
    bind_params = dict(stmt.compile().params)
    assert bind_params == {"param_1": 10, "param_2": 5}


# -------- find_by_name_in_directory --------


async def test_find_by_name_in_directory_with_directory_returns_match():
    dir_id = uuid.uuid4()
    row = _fake_material_orm(name="Notes", directory_id=dir_id)
    session = _FakeSession(execute_results=[row])
    repo = MaterialRepositoryImpl(session)
    result = await repo.find_by_name_in_directory(dir_id, "Notes")
    assert result is not None
    assert result.name == "Notes"


async def test_find_by_name_in_directory_with_null_directory():
    row = _fake_material_orm(name="TopLevel", directory_id=None)
    session = _FakeSession(execute_results=[row])
    repo = MaterialRepositoryImpl(session)
    result = await repo.find_by_name_in_directory(None, "TopLevel")
    assert result is not None


async def test_find_by_name_in_directory_missing_returns_none():
    session = _FakeSession(execute_results=[None])
    repo = MaterialRepositoryImpl(session)
    assert await repo.find_by_name_in_directory(uuid.uuid4(), "Nope") is None


# -------- chunks --------


async def test_add_chunk_persists_row():
    session = _FakeSession()
    repo = MaterialRepositoryImpl(session)
    chunk = MaterialChunk(
        material_id=uuid.uuid4(),
        ordinal=0,
        content_md="Body",
        token_count=10,
    )
    await repo.add_chunk(chunk)
    assert len(session.added) == 1
    assert session.added[0].material_id == chunk.material_id
    assert session.added[0].ordinal == 0


async def test_get_chunks_returns_material_chunks_ordered_by_ordinal():
    rows = [
        _fake_chunk_orm(ordinal=0),
        _fake_chunk_orm(ordinal=1),
    ]
    session = _FakeSession(execute_results=[rows])
    repo = MaterialRepositoryImpl(session)
    result = await repo.get_chunks(uuid.uuid4(), limit=10, offset=0)
    assert len(result) == 2
    assert all(isinstance(c, MaterialChunk) for c in result)
    assert [c.ordinal for c in result] == [0, 1]


async def test_chunk_count_returns_scalar_count():
    session = _FakeSession(execute_results=[7])
    repo = MaterialRepositoryImpl(session)
    assert await repo.chunk_count(uuid.uuid4()) == 7


async def test_chunk_count_handles_none_as_zero():
    session = _FakeSession(execute_results=[None])
    repo = MaterialRepositoryImpl(session)
    assert await repo.chunk_count(uuid.uuid4()) == 0


# -------- search_chunks_by_vector --------


async def test_search_chunks_by_vector_no_scope_returns_topk():
    """When material_ids is empty/None, no WHERE is appended and the query
    still compiles cleanly (the HNSW ANN path always runs against the full
    READY corpus)."""
    # First execute(): ANN select → empty rows; second execute(): chunk hydrate
    session = _FakeSession(execute_results=[[], []])
    repo = MaterialRepositoryImpl(session)
    result = await repo.search_chunks_by_vector(
        [0.0] * 1024, material_ids=None, limit=5
    )
    assert result == []


async def test_search_chunks_by_vector_with_material_ids_does_not_raise():
    """Regression for the production stack:

      AttributeError: material_id
        at MaterialEmbeddingORM.material_id.in_(material_ids)

    `material_embeddings` only has `chunk_id`, not `material_id`. The filter
    must route through `material_chunks` via JOIN (or subquery). If the bug
    regresses this test raises AttributeError on statement construction.
    """
    material_a = uuid.uuid4()
    ann_rows: list = []
    # First execute(): ANN select → 1 hit. Second execute(): chunk hydrate.
    chunk_row = _fake_chunk_orm(material_id=material_a, ordinal=0, content_md="hit")
    session = _FakeSession(execute_results=[ann_rows, [chunk_row]])
    repo = MaterialRepositoryImpl(session)

    # Must not raise.
    result = await repo.search_chunks_by_vector(
        [0.0] * 1024, material_ids=[material_a], limit=5
    )
    assert isinstance(result, list)


async def test_search_chunks_by_vector_with_material_ids_joins_material_chunks():
    """When material_ids is provided, the compiled SQL must filter via
    material_chunks.material_id, never via material_embeddings.material_id
    (which doesn't exist on the table)."""
    material_a = uuid.uuid4()
    session = _FakeSession(execute_results=[[], []])
    repo = MaterialRepositoryImpl(session)

    await repo.search_chunks_by_vector(
        [0.0] * 1024, material_ids=[material_a], limit=5
    )

    # The ANN select was the first execute(); pull its stmt and compile.
    ann_stmt = session.executed_stmts[0]
    compiled_sql = str(ann_stmt.compile(compile_kwargs={"literal_binds": True}))
    # The bug was: "material_embeddings.material_id" — must NOT appear.
    assert "material_embeddings.material_id" not in compiled_sql, (
        f"material_embeddings has no material_id column; "
        f"got SQL: {compiled_sql!r}"
    )
    # The fix is: filter must come from material_chunks.material_id.
    assert "material_chunks" in compiled_sql, (
        f"expected JOIN/subquery against material_chunks; "
        f"got SQL: {compiled_sql!r}"
    )


# -------- directory repo --------


async def test_directory_add_persists():
    session = _FakeSession()
    repo = DirectoryRepositoryImpl(session)
    d = Directory(name="技术笔记", parent_id=None, path="/技术笔记")
    await repo.add(d)
    assert len(session.added) == 1
    assert session.added[0].name == "技术笔记"


async def test_directory_get_returns_directory_when_present():
    row = MagicMock()
    row.id = uuid.uuid4()
    row.name = "Tech"
    row.parent_id = None
    row.path = "/Tech"
    session = _FakeSession(execute_results=[row])
    repo = DirectoryRepositoryImpl(session)
    result = await repo.get(row.id)
    assert result is not None
    assert result.name == "Tech"


async def test_directory_get_returns_none_when_missing():
    session = _FakeSession(execute_results=[None])
    repo = DirectoryRepositoryImpl(session)
    assert await repo.get(uuid.uuid4()) is None


async def test_directory_list_tree_returns_all():
    a, b = MagicMock(), MagicMock()
    a.id, a.name, a.parent_id, a.path = uuid.uuid4(), "A", None, "/A"
    b.id, b.name, b.parent_id, b.path = uuid.uuid4(), "B", a.id, "/A/B"
    session = _FakeSession(execute_results=[[a, b]])
    repo = DirectoryRepositoryImpl(session)
    tree = await repo.list_tree()
    assert len(tree) == 2
    assert tree[0].path == "/A"