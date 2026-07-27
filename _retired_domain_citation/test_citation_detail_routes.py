"""Integration tests for US5 / T124 citation-detail HTTP endpoints.

Exercises the new routes against a real ``craftink_test`` PG database:

    GET /v1/material-chunks/{chunk_id}    Single material chunk detail.
    GET /v1/web-sources/{web_source_id}   Single web source detail.

Both endpoints are wired to dedicated repository methods. The test
seeds one chunk + one web_source row directly via the ORM, then asserts
the HTTP envelope shape and that a missing id resolves to ``{data: null}``
(rather than 404 — these are detail lookups consumed by the
``CitationPanel`` frontend, where a missing source should render an
"unavailable" placeholder without breaking the page).
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Make api package importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# Reuse the integration harness's DB env setup so settings resolve cleanly.
from tests.integration.conftest import os as _os  # type: ignore[attr-defined]  # noqa: F401

# Imported AFTER conftest env defaults above.
from app.infrastructure.db.models import (  # noqa: E402
    MaterialChunkORM,
    MaterialORM,
    WebSourceORM,
)


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def citation_client():
    """Standalone ASGI client + real PG with one chunk + one web_source row.

    Mirrors the shared ``app_client`` harness's pattern: install the test
    engine into ``db_session`` so the route's ``get_session`` dependency
    and the module-level session factory share the same loop. After the
    test, restore the original engine/factory so subsequent tests don't
    see leaked connections.
    """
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

    # Truncate first to isolate.
    async with engine.begin() as conn:
        result = await conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        )
        tables = [row[0] for row in result.fetchall()]
        if tables:
            await conn.execute(
                text(f'TRUNCATE TABLE {", ".join(f"\"{t}\"" for t in tables)} RESTART IDENTITY CASCADE')
            )

    material_id = uuid.uuid4()
    chunk_id = uuid.uuid4()
    web_source_id = uuid.uuid4()

    async with factory() as s:
        s.add(MaterialORM(
            id=material_id,
            name="材料 A",
            material_type="MARKDOWN",
            status="READY",
            tags=[],
        ))
        # Flush the parent row before inserting the chunk so the FK resolves.
        await s.flush()
        s.add(MaterialChunkORM(
            id=chunk_id,
            material_id=material_id,
            ordinal=1,
            content_md="材料内容片段,用于 CitationPanel 测试。",
            token_count=12,
        ))
        s.add(WebSourceORM(
            id=web_source_id,
            source_url="https://example.com/citation-test",
            archived_html_path="/tmp/dummy.html",
            archive_hash="abc123",
        ))
        await s.commit()

    # Install the test engine/factory so the route uses our loop.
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
            yield {
                "client": client,
                "chunk_id": chunk_id,
                "web_source_id": web_source_id,
                "material_id": material_id,
            }
    finally:
        app.dependency_overrides.clear()
        db_session._engine = real_engine
        db_session._session_factory = real_factory
        await engine.dispose()


async def test_material_chunk_detail_returns_seeded_chunk(citation_client):
    resp = await citation_client["client"].get(
        f"/v1/material-chunks/{citation_client['chunk_id']}"
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "data" in body
    data = body["data"]
    assert data is not None
    assert data["id"] == str(citation_client["chunk_id"])
    assert data["material_id"] == str(citation_client["material_id"])
    assert data["ordinal"] == 1
    assert "材料内容片段" in data["content_md"]
    assert data["token_count"] == 12


async def test_material_chunk_detail_missing_returns_null_envelope(citation_client):
    """Missing id returns 200 + {data: null} so the frontend can render a
    placeholder without an exception in the React tree."""
    missing = uuid.uuid4()
    resp = await citation_client["client"].get(f"/v1/material-chunks/{missing}")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"data": None}


async def test_web_source_detail_returns_seeded_source(citation_client):
    resp = await citation_client["client"].get(
        f"/v1/web-sources/{citation_client['web_source_id']}"
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    data = body["data"]
    assert data is not None
    assert data["id"] == str(citation_client["web_source_id"])
    assert data["source_url"] == "https://example.com/citation-test"
    # title is intentionally None today — the column doesn't exist on web_sources.
    assert data["title"] is None
    assert "fetched_at" in data and data["fetched_at"]


async def test_web_source_detail_missing_returns_null_envelope(citation_client):
    missing = uuid.uuid4()
    resp = await citation_client["client"].get(f"/v1/web-sources/{missing}")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"data": None}


async def test_citation_routes_appear_in_openapi(citation_client):
    """Routes are documented in the OpenAPI surface — guards against
    accidental unmount during refactors."""
    resp = await citation_client["client"].get("/openapi.json")
    assert resp.status_code == 200
    spec = resp.json()
    assert "/v1/material-chunks/{chunk_id}" in spec["paths"]
    assert "/v1/web-sources/{web_source_id}" in spec["paths"]
    assert "get" in spec["paths"]["/v1/material-chunks/{chunk_id}"]
    assert "get" in spec["paths"]["/v1/web-sources/{web_source_id}"]
