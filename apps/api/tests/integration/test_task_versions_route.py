"""Integration tests for US5 / T126 task-versions listing endpoint.

``GET /v1/tasks/{id}/versions`` powers the frontend ``ArticleDiffView``
picker. We seed a task + three article versions directly via ORM and
verify the route returns them ordered by ``version_index`` ASC.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.integration.conftest import os as _os  # noqa: F401  (forces env defaults)

from app.infrastructure.db.models import (  # noqa: E402
    ArticleTaskORM,
    ArticleVersionORM,
    LlmProviderConfigORM,
    TaskRunORM,
    WritingStyleORM,
)


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def versions_client():
    from app.infrastructure.db import session as db_session
    from app.infrastructure.db.session import get_session
    from app.main import create_app
    from sqlalchemy import text

    engine = create_async_engine(
        "postgresql+asyncpg://craftink@localhost:5432/craftink_test",
        echo=False,
        pool_size=2,
        max_overflow=4,
    )
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    async with engine.begin() as conn:
        result = await conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        )
        tables = [row[0] for row in result.fetchall()]
        if tables:
            await conn.execute(
                text(f'TRUNCATE TABLE {", ".join(f"\"{t}\"" for t in tables)} RESTART IDENTITY CASCADE')
            )

    owner_id = uuid.uuid4()
    task_id = uuid.uuid4()
    run_id = uuid.uuid4()
    style_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    versions = [uuid.uuid4() for _ in range(3)]

    async with factory() as s:
        # FK prereqs: article_tasks needs style_id + llm_provider_config_id.
        s.add(WritingStyleORM(id=style_id, name="diff-test-style", owner_id=owner_id))
        s.add(LlmProviderConfigORM(
            id=provider_id, display_name="diff-stub-provider", base_url="http://stub/v1",
            api_key_ciphertext="stub", model_name="stub-model",
        ))
        await s.flush()
        s.add(ArticleTaskORM(
            id=task_id,
            owner_id=owner_id,
            created_by=owner_id,
            topic="diff test task",
            status="WAITING_REVIEW",
            max_reflection_rounds=3,
            style_id=style_id,
            llm_provider_config_id=provider_id,
        ))
        await s.flush()
        s.add(TaskRunORM(
            id=run_id,
            task_id=task_id,
            run_index=1,
            status="COMPLETED",
        ))
        await s.flush()
        # Insert versions out of order to confirm the route sorts ASC.
        for i, vid in enumerate([versions[2], versions[0], versions[1]]):
            s.add(ArticleVersionORM(
                id=vid,
                task_id=task_id,
                run_id=run_id,
                version_index=[3, 1, 2][i],
                status="COMPLETED",
            ))
        await s.commit()

    real_engine = db_session._engine
    real_factory = db_session._session_factory
    db_session._engine = engine
    db_session._session_factory = factory

    app = create_app()

    async def _override():
        async with factory() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_session] = _override

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield {"client": client, "task_id": task_id, "version_ids": versions}
    finally:
        app.dependency_overrides.clear()
        db_session._engine = real_engine
        db_session._session_factory = real_factory
        await engine.dispose()


async def test_list_task_versions_returns_sorted_asc(versions_client):
    resp = await versions_client["client"].get(
        f"/v1/tasks/{versions_client['task_id']}/versions"
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    data = body["data"]
    assert len(data) == 3
    indices = [v["version_index"] for v in data]
    assert indices == [1, 2, 3], f"expected ascending order, got {indices}"
    # All three seeded ids present, regardless of order.
    returned_ids = {v["id"] for v in data}
    assert returned_ids == {str(v) for v in versions_client["version_ids"]}


async def test_list_task_versions_empty_for_task_without_versions(versions_client):
    """A task with no versions (e.g. still in DRAFT before any run completed)
    must return ``{data: []}``, not 404 — the frontend uses this to render
    the empty state in ArticleDiffView."""
    random_id = uuid.uuid4()
    resp = await versions_client["client"].get(f"/v1/tasks/{random_id}/versions")
    assert resp.status_code == 200
    assert resp.json() == {"data": []}
