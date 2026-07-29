"""Integration-test harness for Phase 6 (US4) + Phase 7 (US5).

Wires the real FastAPI app to a real local PostgreSQL database (separate
``craftink_test`` DB so the app's ``craftink`` DB is never disturbed) and
TRUNCATEs every public table between tests. Per the user's directive:
**no fake/mock data sources** — tests exercise real PG, real pgvector
extension, real LangGraph PostgresSaver, etc.

The schema is expected to be pre-provisioned by ``alembic upgrade head``
against ``craftink_test``. This harness only manages row-level isolation,
not schema creation.

Celery is stubbed (``send_task`` returns a fake ``AsyncResult``) because no
broker is running locally. ``control.revoke`` is already try/excepted in
``cancel_task.py``, so cancel still works end-to-end.
"""
from __future__ import annotations

import asyncio
import base64
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Iterable

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

# Make the api package importable from this folder.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# Sane defaults so settings.py imports cleanly. The settings lru_cache is
# cleared at module-import time so that putting these BEFORE the imports
# of app.* lets them take effect on the first get_settings() call.
os.environ.setdefault("JWT_SECRET", "test-secret-do-not-use-in-prod")
os.environ.setdefault(
    "API_KEY_ENCRYPTION_KEK",
    base64.b64encode(b"0" * 32).decode("ascii"),
)
# Force the integration harness to use the dedicated test DB regardless of
# any .env / shell override.
os.environ["DATABASE_URL"] = "postgresql+asyncpg://craftink@localhost:5432/craftink_test"
os.environ["SYNC_DATABASE_URL"] = "postgresql://craftink@localhost:5432/craftink_test"
os.environ["APP_ENV"] = "test"
# Force the deterministic LLM stand-in for ALL integration tests. The graph's
# _resolve_provider now reads task.llm_provider_config_id + LlmProviderFactory
# (real MinMax/GLM) by default; without this override, every graph-running
# test would try to hit a real LLM API (the seeded stub config's api_key
# ciphertext is "stub", which won't decrypt). Real-LLM validation lives in
# test_real_llm_smoke.py, gated on LLM_SMOKE_* env vars.
os.environ["LLM_MODE"] = "deterministic"


def _all_public_table_names(conn) -> list[str]:
    """Return every public.table_name in alphabetical order. Used by TRUNCATE
    so tests don't have to reason about FK dependency order."""
    rows = conn.exec_driver_sql(
        "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename"
    ).fetchall()
    return [r[0] for r in rows]


@pytest_asyncio.fixture
async def app_client():
    """Yield ``(app, httpx_client, engine)`` bound to the real ``craftink_test``
    PG DB. TRUNCATEs every public table before yielding so each test starts
    from an empty DB.

    Both the FastAPI ``get_session`` dependency AND the module-level session
    factory (used by ``run_draft_only`` / graph via ``transaction()``) are
    repointed at the test engine, so HTTP routes and direct worker calls
    share the same rows.
    """
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.infrastructure.db import session as db_session
    from app.infrastructure.db.session import get_session
    from app.infrastructure.celery.app import celery_app
    from app.main import create_app

    engine = create_async_engine(
        os.environ["DATABASE_URL"],
        echo=False,
        pool_size=5,
        max_overflow=10,
    )

    # Reset row-level state between tests. CASCADE handles FK order.
    async with engine.begin() as conn:
        result = await conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        )
        tables = [row[0] for row in result.fetchall()]
        if tables:
            await conn.execute(
                text(f'TRUNCATE TABLE {", ".join(f"\"{t}\"" for t in tables)} RESTART IDENTITY CASCADE')
            )

    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    real_engine = db_session._engine
    real_factory = db_session._session_factory
    db_session._engine = engine
    db_session._session_factory = factory

    # Stub Celery send_task — no broker in tests.
    real_send_task = celery_app.send_task
    celery_app.send_task = lambda *a, **k: SimpleNamespace(id=f"celery-fake-{uuid.uuid4().hex}")  # type: ignore[assignment]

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
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        try:
            yield app, client, engine
        finally:
            app.dependency_overrides.clear()
            celery_app.send_task = real_send_task  # type: ignore[assignment]
            db_session._engine = real_engine
            db_session._session_factory = real_factory
            await engine.dispose()


def _all_public_table_names_sync(conn) -> list[str]:
    """Unused — kept as a comment marker for the sync-API alternative.

    AsyncConnection.execute returns a coroutine; to_thread() can't be used
    with it because the thread would receive an unawaited coroutine.
    Use ``await conn.execute(text(...)).fetchall()`` instead.
    """


@pytest_asyncio.fixture
async def seeded_prereqs(app_client):
    """Insert one WritingStyle + a single StyleVersion + LlmProviderConfig so
    CreateTaskCommand's FK validation passes AND the style has a concrete
    current pointer (2026-07-29 reversal — without the version row,
    create_task raises 409 "no current version"). Returns the two ids the
    create-task body needs.

    The B5 fix (also part of the reversal plan): seed a VERSION row alongside
    the WritingStyleORM and point ``current_version_id`` at it. Pre-reversal
    fixtures only created the style row, which made every integration test
    that hit POST /v1/tasks 409 with the new ConflictError. The default
    description seeded here is "集成测试风格默认描述" — distinct enough that
    a test that asserts "drafter's system message contains the style text"
    can find it after the message is rebuilt.
    """
    from app.infrastructure.db import session as db_session
    from app.infrastructure.db.models import (
        LlmProviderConfigORM,
        WritingStyleORM,
        WritingStyleVersionORM,
    )

    factory = db_session._session_factory
    assert factory is not None, "app_client must run first to install the test factory"

    style_id = uuid.uuid4()
    version_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    owner_id = uuid.uuid4()

    async with factory() as s:
        version = WritingStyleVersionORM(
            id=version_id,
            writing_style_id=style_id,
            description="集成测试风格默认描述",
            source="MANUAL",
            version_label="default",
            created_by=owner_id,
        )
        s.add(version)
        style = WritingStyleORM(
            id=style_id,
            name="集成测试风格",
            owner_id=owner_id,
            current_version_id=version_id,
        )
        s.add(style)
        s.add(
            LlmProviderConfigORM(
                id=provider_id, display_name="stub-provider", base_url="http://stub/v1",
                api_key_ciphertext="stub", model_name="stub-model",
            )
        )
        await s.commit()

    return {
        "style_id": str(style_id),
        "style_version_id": str(version_id),
        "llm_provider_config_id": str(provider_id),
    }


async def create_task(client: AsyncClient, prereqs: dict, topic: str) -> tuple[str, str]:
    """POST /v1/tasks and return ``(task_id, run_id)``."""
    resp = await client.post("/v1/tasks", json={"topic": topic, **prereqs})
    assert resp.status_code == 201, resp.text
    task_id = resp.json()["data"]["id"]
    detail = (await client.get(f"/v1/tasks/{task_id}")).json()["data"]
    run = detail["latest_run"]
    assert run is not None, "create did not produce a run"
    return task_id, run["id"]


def _ensure_tables(tables: Iterable[str]) -> str:
    """Build a TRUNCATE statement for the given table names. Quoted to
    handle reserved keywords."""
    return ", ".join(f'"{t}"' for t in tables)