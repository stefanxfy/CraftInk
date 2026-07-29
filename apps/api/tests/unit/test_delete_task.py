"""Tests for the task deletion flow (application + repo + route).

Covers:

- ``DeleteTaskHandler`` happy path (FAILED / CANCELLED task → None).
- ``DeleteTaskHandler`` state guard (active task → ``IllegalStateTransition``).
- ``DeleteTaskHandler`` 404 path (missing task id).
- ``ArticleTaskRepositoryImpl.delete`` cascade order — every dependent
  row is wiped along with the parent ``article_tasks`` row.
- ``ArticleTaskRepositoryImpl.delete`` return value semantics
  (``True`` / ``False``).
- HTTP route behaviour: 204 on success, 409 on non-deletable status,
  404 on missing, and that the cascade actually fires against the
  underlying ORM tables (verified by querying the same tables after
  the DELETE).
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from app.adapters.persistence.task_repository import ArticleTaskRepositoryImpl
from app.application.commands.delete_task import DeleteTaskCommand, DeleteTaskHandler
from app.domain.shared.errors import IllegalStateTransition, NotFoundError
from app.domain.task.article_task import ArticleTask


# ------------------------------------------------------------------
# Fixtures: in-memory SQLite with a real schema (so FK behaviour
# matches production), with one task populated.
# ------------------------------------------------------------------


@pytest.fixture
async def session() -> AsyncSession:
    """Spin up an isolated in-memory sqlite + all ORM tables."""
    from app.infrastructure.db.models import SQLModel

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


async def _seed_minimal_task(session: AsyncSession, status: str = "FAILED"):
    """Insert one task + a run + a version + a paragraph + a review +
    a reflection round + a usage metric + a task_event.

    Every dependent table gets a row so the cascade test can prove
    all of them actually disappear. Per-paragraph citations (FR-011)
    were removed in phase 2.
    """
    from app.infrastructure.db.models import (
        ArticleTaskORM,
        ArticleVersionORM,
        ParagraphORM,
        ReflectionRoundORM,
        ReviewORM,
        WritingStyleORM,
        WritingStyleVersionORM,
        TaskEventORM,
        TaskRunORM,
        UsageMetricORM,
    )

    task_id = uuid.uuid4()
    run_id = uuid.uuid4()
    version_id = uuid.uuid4()
    paragraph_id = uuid.uuid4()
    style_id = uuid.uuid4()
    style_version_id = uuid.uuid4()

    # After the 2026-07-29 reversal, article_tasks.style_version_id is a
    # non-null FK to writing_style_versions (NOT writing_styles). We seed a
    # style group + one version, point current_version_id at it, and pin
    # that version on the task. The cascade never touches writing_styles
    # or writing_style_versions, but seeding both lets us turn
    # PRAGMA foreign_keys=ON for a faithful cascade ordering check
    # (postgres equivalent).
    session.add(
        WritingStyleORM(
            id=style_id,
            name="x",
            owner_id=uuid.uuid4(),
            current_version_id=style_version_id,
        )
    )
    session.add(
        WritingStyleVersionORM(
            id=style_version_id,
            writing_style_id=style_id,
            description="x-style-version",
            source="MANUAL",
        )
    )
    session.add(
        ArticleTaskORM(
            id=task_id,
            topic="deleteme",
            status=status,
            max_reflection_rounds=2,
            web_search_enabled=False,
            use_knowledge_base=True,
            selected_material_ids=[],
            style_version_id=style_version_id,
            llm_provider_config_id=None,
            created_by=uuid.uuid4(),
        )
    )
    session.add(
        TaskRunORM(
            id=run_id,
            task_id=task_id,
            run_index=1,
            status="FAILED" if status == "FAILED" else status,
        )
    )
    session.add(
        ArticleVersionORM(
            id=version_id,
            run_id=run_id,
            task_id=task_id,
            version_index=1,
            title="x",
            status="DRAFT",
            snapshot_diff_summary={},
        )
    )
    session.add(
        ParagraphORM(
            id=paragraph_id,
            article_version_id=version_id,
            paragraph_id="p1",
            ordinal=1,
            content_md="x",
        )
    )
    session.add(
        ReviewORM(
            article_version_id=version_id,
            reviewer_id=uuid.uuid4(),
            score=88,
            comment="x",
            rating_detail={},
            decision="APPROVE",
        )
    )
    session.add(
        ReflectionRoundORM(
            run_id=run_id,
            round_index=1,
            article_version_id=version_id,
            issues=[],
            suggestions=[],
        )
    )
    session.add(
        UsageMetricORM(
            run_id=run_id,
            provider_name="openai",
            model_name="gpt-4",
            prompt_tokens=10,
            completion_tokens=20,
            total_tokens=30,
            elapsed_ms=100,
            extra_json={},
        )
    )
    session.add(
        TaskEventORM(
            task_id=task_id,
            run_id=run_id,
            type="TASK_FAILED" if status == "FAILED" else "TASK_CANCELLED",
            payload_json={"reason": "test"},
            occurred_at=datetime.now(timezone.utc),
        )
    )
    await session.flush()

    return {
        "task_id": task_id,
        "run_id": run_id,
        "version_id": version_id,
        "paragraph_id": paragraph_id,
    }


async def _row_counts(session: AsyncSession, task_id: uuid.UUID) -> dict[str, int]:
    """Helper: how many of each dependent row exist for this task."""
    from sqlalchemy import func, select
    from app.infrastructure.db.models import (
        ArticleTaskORM,
        ArticleVersionORM,
        ParagraphORM,
        ReflectionRoundORM,
        ReviewORM,
        TaskEventORM,
        TaskRunORM,
        UsageMetricORM,
    )

    async def _count(model, **filters) -> int:
        stmt = select(func.count()).select_from(model)
        for k, v in filters.items():
            stmt = stmt.where(getattr(model, k) == v)
        return int((await session.execute(stmt)).scalar_one())

    return {
        "tasks": await _count(ArticleTaskORM, id=task_id),
        "runs": await _count(TaskRunORM, task_id=task_id),
        "versions": await _count(ArticleVersionORM, task_id=task_id),
        "paragraphs": await _count(ParagraphORM),
        "reviews": await _count(ReviewORM),
        "reflections": await _count(ReflectionRoundORM),
        "usage": await _count(UsageMetricORM),
        "events": await _count(TaskEventORM, task_id=task_id),
    }


# ------------------------------------------------------------------
# Application handler (in-memory repo fake)
# ------------------------------------------------------------------


class _FakeTaskRepo:
    def __init__(self, task: ArticleTask | None = None) -> None:
        self._task = task
        self.deleted: list[uuid.UUID] = []

    async def get(self, task_id):
        return self._task if self._task and self._task.id == task_id else None

    async def delete(self, task_id):
        # Simulate the repo contract: returns True when the row existed
        # and was removed, False otherwise.
        if self._task and self._task.id == task_id:
            self.deleted.append(task_id)
            self._task = None
            return True
        return False


def _fake_domain_task(status: str) -> ArticleTask:
    """Domain ArticleTask in a specific status (bypass normal transitions)."""
    t = ArticleTask(
        topic="x",
        max_reflection_rounds=2,
        web_search_enabled=False,
        use_knowledge_base=True,
        selected_material_ids=[],
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=None,
        created_by=uuid.uuid4(),
    )
    t.status = status  # bypass transition machinery for test fixtures
    return t


def test_handler_deletes_failed_task_and_returns_none():
    task = _fake_domain_task("FAILED")
    repo = _FakeTaskRepo(task)
    handler = DeleteTaskHandler(repo)

    result = asyncio.run(handler.handle(DeleteTaskCommand(task_id=task.id)))

    assert result is None
    assert repo.deleted == [task.id]


def test_handler_deletes_cancelled_task():
    task = _fake_domain_task("CANCELLED")
    repo = _FakeTaskRepo(task)
    handler = DeleteTaskHandler(repo)

    asyncio.run(handler.handle(DeleteTaskCommand(task_id=task.id)))

    assert repo.deleted == [task.id]


@pytest.mark.parametrize("status", ["DRAFT", "QUEUED", "RUNNING", "COMPLETED"])
def test_handler_rejects_non_deletable_status_with_409(status: str):
    """The domain guard fires before the repo delete; the task is
    untouched in the fake so the cascade never ran."""
    task = _fake_domain_task(status)
    repo = _FakeTaskRepo(task)
    handler = DeleteTaskHandler(repo)

    with pytest.raises(IllegalStateTransition):
        asyncio.run(handler.handle(DeleteTaskCommand(task_id=task.id)))

    assert repo.deleted == []  # cascade never ran
    assert task.status == status  # task untouched


def test_handler_missing_task_raises_not_found():
    handler = DeleteTaskHandler(_FakeTaskRepo(task=None))

    with pytest.raises(NotFoundError) as excinfo:
        asyncio.run(handler.handle(DeleteTaskCommand(task_id=uuid.uuid4())))

    assert excinfo.value.code == "NOT_FOUND"


def test_handler_race_window_reraises_not_found():
    """If the row vanished between ``get`` and ``delete`` the handler
    surfaces a clean 404 rather than pretending success."""
    task = _fake_domain_task("FAILED")
    repo = _FakeTaskRepo(task)

    # Simulate the race: ``get`` saw it, ``delete`` won't.
    class _RaceyRepo(_FakeTaskRepo):
        async def get(self, task_id):
            return task

        async def delete(self, task_id):
            return False  # gone before delete

    handler = DeleteTaskHandler(_RaceyRepo(task))
    with pytest.raises(NotFoundError):
        asyncio.run(handler.handle(DeleteTaskCommand(task_id=task.id)))


# ------------------------------------------------------------------
# Real-ORM cascade against in-memory SQLite.
#
# SQLite enforces FKs only when ``PRAGMA foreign_keys=ON``; we keep it
# off (sqlite default) for these tests because seeding a fully-satisfied
# FK graph is more bookkeeping than the cascade itself. The cascade
# SQL is what we're testing here — FK behaviour at runtime is the
# postgres safety net, not unit-test territory.
# ------------------------------------------------------------------


async def test_repo_cascade_wipes_every_dependent_row(session):
    seeds = await _seed_minimal_task(session, status="FAILED")
    task_id = seeds["task_id"]

    # Sanity check: every fixture row actually landed where we expect.
    before = await _row_counts(session, task_id)
    assert before == {
        "tasks": 1,
        "runs": 1,
        "versions": 1,
        "paragraphs": 1,
        "reviews": 1,
        "reflections": 1,
        "usage": 1,
        "events": 1,
    }

    repo = ArticleTaskRepositoryImpl(session)
    deleted = await repo.delete(task_id)
    await session.commit()

    assert deleted is True
    after = await _row_counts(session, task_id)
    assert after == {
        "tasks": 0,
        "runs": 0,
        "versions": 0,
        "paragraphs": 0,
        "reviews": 0,
        "reflections": 0,
        "usage": 0,
        "events": 0,
    }


async def test_repo_delete_returns_false_when_missing(session):
    repo = ArticleTaskRepositoryImpl(session)
    deleted = await repo.delete(uuid.uuid4())
    await session.commit()
    assert deleted is False


async def test_repo_delete_is_noop_when_task_has_no_runs(session):
    """A FAILED task that never produced a run still deletes cleanly."""
    from app.infrastructure.db.models import (
        ArticleTaskORM,
        WritingStyleORM,
        WritingStyleVersionORM,
    )

    task_id = uuid.uuid4()
    style_id = uuid.uuid4()
    style_version_id = uuid.uuid4()
    session.add(
        WritingStyleORM(
            id=style_id,
            name="x",
            owner_id=uuid.uuid4(),
            current_version_id=style_version_id,
        )
    )
    session.add(
        WritingStyleVersionORM(
            id=style_version_id,
            writing_style_id=style_id,
            description="x",
            source="MANUAL",
        )
    )
    session.add(
        ArticleTaskORM(
            id=task_id,
            topic="nope",
            status="FAILED",
            max_reflection_rounds=2,
            web_search_enabled=False,
            use_knowledge_base=True,
            selected_material_ids=[],
            style_version_id=style_version_id,
            llm_provider_config_id=None,
            created_by=uuid.uuid4(),
        )
    )
    await session.flush()

    repo = ArticleTaskRepositoryImpl(session)
    deleted = await repo.delete(task_id)
    await session.commit()

    assert deleted is True
    counts = await _row_counts(session, task_id)
    assert counts == {k: 0 for k in counts}


# ------------------------------------------------------------------
# Route-level test: DELETE /tasks/{task_id}
#
# Wires the real route + the real persistence into a FastAPI app and
# drives it with httpx's async transport. ``get_session`` is overridden
# to yield our in-memory session.
# ------------------------------------------------------------------


async def test_route_delete_returns_204_and_removes_task(session):
    from app.adapters.http.routes import tasks as tasks_route

    seeds = await _seed_minimal_task(session, status="CANCELLED")
    task_id = seeds["task_id"]

    # Override the FastAPI dependency so the route uses OUR session.
    from app.infrastructure.db.session import get_session

    async def _override_session():
        yield session

    app = FastAPI()
    app.include_router(tasks_route.router, prefix="/tasks")
    app.dependency_overrides[get_session] = _override_session

    # Re-register the DomainError exception handler locally — the
    # global wiring lives in main.py and we don't load it here.
    from app.adapters.http.errors import DomainErrorHandler
    from app.domain.shared.errors import DomainError
    app.add_exception_handler(DomainError, DomainErrorHandler())

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/tasks/{task_id}")

    assert resp.status_code == 204
    counts = await _row_counts(session, task_id)
    assert counts["tasks"] == 0
    assert counts["runs"] == 0
    assert counts["events"] == 0


async def test_route_delete_409_on_active_task(session):
    from app.adapters.http.routes import tasks as tasks_route
    from app.infrastructure.db.session import get_session

    seeds = await _seed_minimal_task(session, status="RUNNING")
    task_id = seeds["task_id"]

    async def _override_session():
        yield session

    app = FastAPI()
    app.include_router(tasks_route.router, prefix="/tasks")
    app.dependency_overrides[get_session] = _override_session
    from app.adapters.http.errors import DomainErrorHandler
    from app.domain.shared.errors import DomainError
    app.add_exception_handler(DomainError, DomainErrorHandler())

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/tasks/{task_id}")

    # Active tasks must surface 409, not 204 — they should be cancelled
    # before delete, never hard-deleted out of motion.
    assert resp.status_code == 409
    # Row must still be there after a rejected delete.
    counts = await _row_counts(session, task_id)
    assert counts["tasks"] == 1
    assert counts["runs"] == 1


async def test_route_delete_404_when_task_id_unknown(session):
    from app.adapters.http.routes import tasks as tasks_route
    from app.infrastructure.db.session import get_session

    async def _override_session():
        yield session

    app = FastAPI()
    app.include_router(tasks_route.router, prefix="/tasks")
    app.dependency_overrides[get_session] = _override_session
    from app.adapters.http.errors import DomainErrorHandler
    from app.domain.shared.errors import DomainError
    app.add_exception_handler(DomainError, DomainErrorHandler())

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(f"/tasks/{uuid.uuid4()}")

    assert resp.status_code == 404
