"""Unit tests for SearchMaterialQuery (T082 / US3 / FR-006).

Uses an in-memory fake repository and a fake async session that captures
the pg_trgm query attempt (or absence). Validates that the query composes
filters correctly and that pg_trgm failure degrades gracefully.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import pytest

from app.application.queries.material_search import SearchMaterialQuery
from app.domain.knowledge.material import Material


class _FakeRepo:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.materials: dict[uuid.UUID, Material] = {}

    async def search_with_filters(
        self,
        *,
        directory_id=None,
        status=None,
        keyword=None,
        tags=None,
        limit=50,
        offset=0,
    ):
        self.calls.append(
            dict(
                directory_id=directory_id,
                status=status,
                keyword=keyword,
                tags=tags,
                limit=limit,
                offset=offset,
            )
        )
        # Apply filters locally so the test is deterministic.
        results = list(self.materials.values())
        if directory_id is not None:
            results = [m for m in results if m.directory_id == directory_id]
        if status is not None:
            results = [m for m in results if m.status == status]
        if keyword:
            results = [m for m in results if keyword.lower() in m.name.lower()]
        if tags:
            results = [m for m in results if any(t in m.tags for t in tags)]
        results.sort(key=lambda m: m.updated_at, reverse=True)
        return results

    async def get(self, material_id: uuid.UUID) -> Material | None:
        return self.materials.get(material_id)


class _FakeSession:
    """Captures pg_trgm query attempts; configurable to raise or return rows."""

    def __init__(self, *, raise_on_chunk_query: bool = False, chunk_hits=None) -> None:
        self.raise_on_chunk_query = raise_on_chunk_query
        self.chunk_hits = chunk_hits or []
        self.chunk_query_count = 0

    async def execute(self, stmt, params=None):
        self.chunk_query_count += 1
        if self.raise_on_chunk_query:
            raise RuntimeError("pg_trgm not installed")

        class _Result:
            def __init__(self, hits):
                self._hits = hits

            def all(self):
                return [(h,) for h in self._hits]

        return _Result(self.chunk_hits)


@pytest.fixture
def fake_repo(monkeypatch):
    repo = _FakeRepo()
    monkeypatch.setattr(
        "app.application.queries.material_search.MaterialRepositoryImpl",
        lambda _session: repo,
    )
    return repo


def _material(name, *, status="READY", directory_id=None, tags=None, updated_at=None):
    return Material(
        id=uuid.uuid4(),
        name=name,
        material_type="MARKDOWN",
        directory_id=directory_id,
        status=status,
        tags=tags or [],
        updated_at=updated_at or datetime.now(timezone.utc),
    )


async def test_keyword_only_search(fake_repo):
    m1 = _material("Python tutorial")
    m2 = _material("Java guide")
    fake_repo.materials = {m1.id: m1, m2.id: m2}

    q = SearchMaterialQuery(_FakeSession())
    results = await q.execute(keyword="python")
    assert [m.name for m in results] == ["Python tutorial"]
    # pg_trgm query was issued because keyword was given.
    assert q._session.chunk_query_count == 1


async def test_keyword_search_with_no_matches_returns_empty(fake_repo):
    fake_repo.materials = {_material("Java").id: _material("Java")}
    q = SearchMaterialQuery(_FakeSession())
    results = await q.execute(keyword="python")
    assert results == []


async def test_tag_only_filter(fake_repo):
    a = _material("a", tags=["ml"])
    b = _material("b", tags=["nlp"])
    c = _material("c", tags=["ml", "nlp"])
    fake_repo.materials = {a.id: a, b.id: b, c.id: c}

    q = SearchMaterialQuery(_FakeSession())
    results = await q.execute(tags=["ml"])
    names = {m.name for m in results}
    assert names == {"a", "c"}


async def test_directory_and_status_combined(fake_repo):
    dir_id = uuid.uuid4()
    other_dir = uuid.uuid4()
    a = _material("a", directory_id=dir_id, status="READY")
    b = _material("b", directory_id=dir_id, status="FAILED")
    c = _material("c", directory_id=other_dir, status="READY")
    fake_repo.materials = {a.id: a, b.id: b, c.id: c}

    q = SearchMaterialQuery(_FakeSession())
    results = await q.execute(directory_id=dir_id, status="READY")
    assert [m.name for m in results] == ["a"]


async def test_no_filters_returns_all(fake_repo):
    a = _material("a")
    b = _material("b")
    fake_repo.materials = {a.id: a, b.id: b}

    q = SearchMaterialQuery(_FakeSession())
    results = await q.execute()
    assert len(results) == 2
    # No keyword → no chunk-similarity query.
    assert q._session.chunk_query_count == 0


async def test_pgtrgm_failure_returns_keyword_results(fake_repo):
    a = _material("python")
    fake_repo.materials = {a.id: a}

    session = _FakeSession(raise_on_chunk_query=True)
    q = SearchMaterialQuery(session)
    results = await q.execute(keyword="python")
    assert [m.name for m in results] == ["python"]


async def test_chunk_hits_unioned_with_ilike(fake_repo):
    """When pg_trgm returns a material id not in the ILIKE results, the union
    should still include it via the `_repo.get` fallback."""
    a = _material("apple")
    b = _material("banana")  # matches via chunk similarity but not name ILIKE
    fake_repo.materials = {a.id: a, b.id: b}

    session = _FakeSession(chunk_hits=[b.id])
    q = SearchMaterialQuery(session)
    results = await q.execute(keyword="apple")
    names = {m.name for m in results}
    assert "apple" in names
    assert "banana" in names


async def test_limit_and_offset_respected(fake_repo):
    for i in range(5):
        fake_repo.materials[_material(f"m{i}").id] = _material(f"m{i}")
    q = SearchMaterialQuery(_FakeSession())
    results = await q.execute(limit=2, offset=1)
    assert len(results) == 2