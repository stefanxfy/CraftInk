"""Unit tests for ListTasksHandler + TaskRepository.search/count (US4 / T095).

These tests use a real SQLite-in-memory DB through the existing
`isolate_env` conftest fixture so we exercise the actual SQL emitted by
``ArticleTaskRepositoryImpl.search``/``count``. The handler tests don't
need a DB — they plug in a fake repo and assert pagination math, sort
whitelist, and the keyword trim/strip path.

Deferred to the batch test run: pytest execution.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.queries.list_tasks import (
    ListTasksHandler,
    ListTasksQuery,
    ORDER_WHITELIST,
    SORT_WHITELIST,
)
from app.domain.shared.errors import ValidationError
from app.domain.task.article_task import ArticleTask

from app.adapters.persistence.task_repository import ArticleTaskRepositoryImpl
from app.infrastructure.db.models import ArticleTaskORM


# ------------------------------------------------------------------
# Fake repo (handler-only tests)
# ------------------------------------------------------------------

class _FakeRepo:
    """Captures the parameters the handler passes and lets the test
    script a deterministic response for rows/total."""

    def __init__(self, rows: list[Any] | None = None, total: int = 0) -> None:
        self._rows = rows or []
        self._total = total
        self.search_calls: list[dict[str, Any]] = []
        self.count_calls: list[dict[str, Any]] = []

    async def search(self, *, statuses, keyword, sort, order, limit, offset):
        self.search_calls.append(
            {
                "statuses": statuses,
                "keyword": keyword,
                "sort": sort,
                "order": order,
                "limit": limit,
                "offset": offset,
            }
        )
        return list(self._rows)

    async def count(self, *, statuses, keyword):
        self.count_calls.append({"statuses": statuses, "keyword": keyword})
        return self._total


def _task(topic: str = "x", status: str = "QUEUED") -> ArticleTask:
    t = ArticleTask(
        topic=topic,
        max_reflection_rounds=2,
        web_search_enabled=False,
        use_knowledge_base=True,
        selected_material_ids=[],
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
    )
    if status in ("QUEUED", "RUNNING", "CANCELLED"):
        t.submit_to_queue()
    if status in ("RUNNING",):
        t.start()
    if status == "CANCELLED":
        t.cancel()
    if status == "FAILED":
        t.submit_to_queue()
        t.start()
        t.status = "FAILED"
    return t


# ------------------------------------------------------------------
# Handler-level tests (fake repo)
# ------------------------------------------------------------------

def test_search_filters_status_and_keyword():
    repo = _FakeRepo(rows=[_task("alpha")], total=1)
    handler = ListTasksHandler(repo)

    rows, total = asyncio.run(
        handler.handle(
            ListTasksQuery(
                statuses=["RUNNING", "QUEUED"],
                keyword="foo  ",
                sort="updated_at",
                order="desc",
                page=1,
                page_size=20,
            )
        )
    )

    assert len(rows) == 1
    assert total == 1
    # Statuses forwarded as-is; keyword trimmed; defaults preserved.
    assert repo.search_calls[0]["statuses"] == ["RUNNING", "QUEUED"]
    assert repo.search_calls[0]["keyword"] == "foo"
    assert repo.search_calls[0]["sort"] == "updated_at"
    assert repo.search_calls[0]["order"] == "desc"
    assert repo.search_calls[0]["limit"] == 20
    assert repo.search_calls[0]["offset"] == 0
    # count called with the same filter
    assert repo.count_calls[0]["statuses"] == ["RUNNING", "QUEUED"]
    assert repo.count_calls[0]["keyword"] == "foo"


def test_search_uses_repo_search_not_in_memory():
    """Regression guard: the legacy bug was to call list_by_status and
    filter the result in Python, which silently dropped page-2 rows.
    Here we ensure the handler forwards the filter verbatim to
    ``repo.search`` instead of post-filtering ``rows``."""
    all_rows = [_task(f"item-{i}") for i in range(20)]
    repo = _FakeRepo(rows=all_rows, total=137)
    handler = ListTasksHandler(repo)

    rows, total = asyncio.run(
        handler.handle(
            ListTasksQuery(
                keyword="needle",
                sort="updated_at",
                order="asc",
                page=2,
                page_size=10,
            )
        )
    )

    # Page 2 offset math is 10; handler must compute that, not the router.
    assert repo.search_calls[0]["offset"] == 10
    assert repo.search_calls[0]["limit"] == 10
    # total is whatever the DB count returned — NOT len(rows).
    assert total == 137
    # Handler must not silently re-filter; the rows the fake returned are
    # the rows the handler returns.
    assert len(rows) == 20


def test_count_returns_total_unaffected_by_page_size():
    repo = _FakeRepo(rows=[], total=42)
    handler = ListTasksHandler(repo)

    _, total = asyncio.run(
        handler.handle(
            ListTasksQuery(page=1, page_size=20)
        )
    )
    assert total == 42
    # page_size does not leak into count() — total reflects filter-only.
    assert repo.count_calls[0].get("limit") is None


def test_sort_whitelist_rejects_unknown_field():
    repo = _FakeRepo()
    handler = ListTasksHandler(repo)

    with pytest.raises(ValidationError) as excinfo:
        asyncio.run(
            handler.handle(
                ListTasksQuery(sort="evil; DROP TABLE article_tasks;--")
            )
        )
    assert excinfo.value.details["field"] == "sort"


def test_order_whitelist_rejects_unknown_value():
    repo = _FakeRepo()
    handler = ListTasksHandler(repo)

    with pytest.raises(ValidationError):
        asyncio.run(handler.handle(ListTasksQuery(order="RANDOM")))


def test_validation_rejects_invalid_pagination():
    repo = _FakeRepo()
    handler = ListTasksHandler(repo)

    with pytest.raises(ValidationError):
        asyncio.run(handler.handle(ListTasksQuery(page=0)))
    with pytest.raises(ValidationError):
        asyncio.run(handler.handle(ListTasksQuery(page_size=0)))
    with pytest.raises(ValidationError):
        asyncio.run(handler.handle(ListTasksQuery(page_size=101)))


def test_empty_statuses_treated_as_no_filter():
    repo = _FakeRepo(rows=[_task("x")], total=1)
    handler = ListTasksHandler(repo)

    _, _ = asyncio.run(handler.handle(ListTasksQuery(statuses=[])))

    # handler converts empty list → None so the SQL omits the WHERE clause
    # and the planner uses the cheaper index path.
    assert repo.search_calls[0]["statuses"] is None
    assert repo.count_calls[0]["statuses"] is None


def test_whitelist_constants_match_documented_columns():
    """If someone adds a sortable column to ArticleTaskORM they must also
    add it to SORT_WHITELIST. Lock the public API here so refactors surface
    a test diff."""
    assert SORT_WHITELIST == frozenset({"updated_at", "created_at", "status", "topic"})
    assert ORDER_WHITELIST == frozenset({"asc", "desc"})


# ------------------------------------------------------------------
# Adapter-level tests (real SQLAlchemy + SQLite memory)
# ------------------------------------------------------------------

@pytest.fixture
async def session():
    """SQLite in-memory + an isolated metadata schema for SQLModel tables."""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    from app.infrastructure.db.models import SQLModel

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


async def _insert(session: AsyncSession, topic: str, status: str = "QUEUED") -> None:
    orm = ArticleTaskORM(
        id=uuid.uuid4(),
        topic=topic,
        status=status,
        max_reflection_rounds=2,
        web_search_enabled=False,
        use_knowledge_base=True,
        selected_material_ids=[],
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
        score_threshold_pass=90,
        created_by=uuid.uuid4(),
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    session.add(orm)
    await session.flush()


@pytest.mark.asyncio
async def test_search_real_db_filters_by_status_and_keyword(session: AsyncSession):
    await _insert(session, "Alpha run", "RUNNING")
    await _insert(session, "Beta still", "QUEUED")
    await _insert(session, "Gamma cancelled", "CANCELLED")
    await _insert(session, "Delta running again", "RUNNING")

    repo = ArticleTaskRepositoryImpl(session)

    rows = await repo.search(
        statuses=["RUNNING", "QUEUED"],
        keyword="run",
        sort="topic",
        order="asc",
        limit=10,
        offset=0,
    )
    assert [r.topic for r in rows] == ["Alpha run", "Delta running again"]


@pytest.mark.asyncio
async def test_count_real_db_unaffected_by_pagination(session: AsyncSession):
    for i in range(7):
        await _insert(session, f"item {i}", "QUEUED")
    for i in range(3):
        await _insert(session, f"other {i}", "RUNNING")

    repo = ArticleTaskRepositoryImpl(session)
    total = await repo.count(statuses=["QUEUED"], keyword=None)
    assert total == 7


@pytest.mark.asyncio
async def test_search_pagination_offset_math(session: AsyncSession):
    # Insert 25 items; page 1 (size 10) → items 0..9 alphabetically, page
    # 2 → items 10..19. Total across pages must equal 25.
    for i in range(25):
        await _insert(session, f"task-{i:02d}", "QUEUED")

    repo = ArticleTaskRepositoryImpl(session)
    page1 = await repo.search(
        statuses=None,
        keyword=None,
        sort="topic",
        order="asc",
        limit=10,
        offset=0,
    )
    page2 = await repo.search(
        statuses=None,
        keyword=None,
        sort="topic",
        order="asc",
        limit=10,
        offset=10,
    )
    total = await repo.count(statuses=None, keyword=None)

    assert len(page1) == 10
    assert len(page2) == 10
    assert total == 25
    # No overlap between pages.
    page1_ids = {t.id for t in page1}
    page2_ids = {t.id for t in page2}
    assert page1_ids.isdisjoint(page2_ids)


@pytest.mark.asyncio
async def test_search_rejects_unknown_sort_field(session: AsyncSession):
    repo = ArticleTaskRepositoryImpl(session)
    with pytest.raises(ValidationError):
        await repo.search(
            statuses=None,
            keyword=None,
            sort="non_existent",
            order="asc",
            limit=10,
            offset=0,
        )
