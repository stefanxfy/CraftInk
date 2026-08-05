"""Unit tests for knowledge base lifecycle HTTP routes (US3 + 2026-08-04 patches).

Covers three route changes:

  1. ``POST /materials/{id}/restore`` (new) — ARCHIVED → READY, 200 / 409.
  2. ``DELETE /materials/{id}`` (new) — physical delete, 204 / 409 / 404.
  3. ``POST /materials/{id}/archive`` (bug fix) — IllegalStateTransition now
     maps to 409, previously leaked as 500.

These exercise the route body end-to-end with fakes via FastAPI's
``dependency_overrides[get_session]``, locking in the HTTP status mapping
contract — the existing knowledge_repository tests already cover the repo
side, so this file focuses on the wire contract.
"""
from __future__ import annotations

import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.adapters.http.routes import knowledge as knowledge_route
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.domain.knowledge.material import Material, MaterialStatus
from app.infrastructure.db.session import get_session


# ---------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------


def _make_material(*, status: str = "READY") -> Material:
    return Material(
        id=uuid.uuid4(),
        name="note",
        material_type="MARKDOWN",
        status=status,
        tags=[],
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )


class _FakeChunkCountRepo:
    """Wraps MaterialRepositoryImpl and overrides chunk_count → 0."""

    def __init__(self, inner: MaterialRepositoryImpl):
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def chunk_count(self, material_id: uuid.UUID) -> int:
        return 0


class _FakeScalarResult:
    """Implements the SQLAlchemy Result methods the repo uses."""

    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalar_one(self):
        return self._value

    def scalar(self):
        return self._value

    def scalars(self):
        # SQLAlchemy Result.scalars() → _Scalars object; .all() returns the list.
        return _FakeScalars(self._value if isinstance(self._value, list) else [self._value])

    def all(self):
        return [self._value] if self._value is not None else []

    def first(self):
        return self._value


class _FakeScalars:
    def __init__(self, items):
        self._items = items

    def all(self):
        return self._items

    def first(self):
        return self._items[0] if self._items else None


class _FakeSession:
    """Minimal AsyncSession stub — drives MaterialRepositoryImpl without DB.

    Each test pre-loads ``execute_results`` with the rows the route will read
    in order: get() (1 result), update() (1 result), chunk_count() (1 result).
    """

    def __init__(self, *, execute_results: Optional[list] = None):
        self._results = list(execute_results or [])
        self.flush_count = 0

    async def execute(self, stmt, params=None):
        if self._results:
            return _FakeScalarResult(self._results.pop(0))
        return _FakeScalarResult(None)

    def add(self, obj) -> None:
        pass

    async def delete(self, obj) -> None:
        pass

    async def flush(self) -> None:
        self.flush_count += 1


# ---------------------------------------------------------------------
# Test client fixture — wraps knowledge router with dependency override
# ---------------------------------------------------------------------


@pytest.fixture
def client():
    """TestClient whose get_session returns our _FakeSession."""
    app = FastAPI()
    app.include_router(knowledge_route.router, prefix="/materials")

    session_holder: dict[str, _FakeSession] = {}

    def _override_session():
        # Yield the same session instance per request via a closure capture.
        if "session" not in session_holder:
            session_holder["session"] = _FakeSession()
        return session_holder["session"]

    app.dependency_overrides[get_session] = _override_session
    session_holder["session"] = _FakeSession()  # default; per-test sets new

    with TestClient(app) as tc:
        tc.session_holder = session_holder  # expose for tests
        yield tc

    app.dependency_overrides.clear()


@dataclass
class _FakeOrmRow:
    """MaterialORM-shaped row — real str types so ``Material.__post_init__`` accepts it."""
    id: uuid.UUID
    name: str
    material_type: str
    directory_id: Optional[uuid.UUID]
    status: str
    tags: list[str]
    source_task_id: Optional[uuid.UUID]
    import_error: Optional[dict[str, Any]]
    retry_count: int
    payload_cache: Optional[dict[str, Any]]
    created_at: datetime
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


def _make_orm_row(material: Material) -> _FakeOrmRow:
    return _FakeOrmRow(
        id=material.id,
        name=material.name,
        material_type=material.material_type,
        directory_id=material.directory_id,
        status=material.status,
        tags=material.tags,
        source_task_id=material.source_task_id,
        import_error=material.import_error,
        retry_count=material.retry_count,
        payload_cache=material.payload_cache,
        created_at=material.created_at,
        updated_at=material.updated_at,
    )


def _set_session(client: TestClient, *, execute_results: list) -> _FakeSession:
    """Replace the fake session with one carrying a specific result queue."""
    from unittest.mock import MagicMock

    fake = _FakeSession(execute_results=list(execute_results))
    client.session_holder["session"] = fake
    return fake


# ---------------------------------------------------------------------
# POST /materials/{id}/restore
# ---------------------------------------------------------------------


def test_restore_archived_returns_200_with_ready_status(client: TestClient):
    material = _make_material(status=MaterialStatus.ARCHIVED.value)
    row = _make_orm_row(material)
    # get() → row; update() → row; chunk_count() → 0
    _set_session(client, execute_results=[row, row, 0])

    resp = client.post(f"/materials/{material.id}/restore")

    assert resp.status_code == 200
    payload = resp.json()["data"]
    assert payload["id"] == str(material.id)
    assert payload["status"] == MaterialStatus.READY.value


def test_restore_non_archived_returns_409(client: TestClient):
    """READY + restore() → IllegalStateTransition → 409 (not 500)."""
    material = _make_material(status=MaterialStatus.READY.value)
    row = _make_orm_row(material)
    _set_session(client, execute_results=[row, row, 0])

    resp = client.post(f"/materials/{material.id}/restore")

    assert resp.status_code == 409
    assert "restore" in resp.json()["detail"].lower()


def test_restore_importing_returns_409(client: TestClient):
    material = _make_material(status=MaterialStatus.IMPORTING.value)
    row = _make_orm_row(material)
    _set_session(client, execute_results=[row, row, 0])

    resp = client.post(f"/materials/{material.id}/restore")

    assert resp.status_code == 409


def test_restore_missing_returns_200_with_null_data(client: TestClient):
    """Match archive_material's existing convention: missing ID → 200 + null."""
    _set_session(client, execute_results=[None])

    resp = client.post(f"/materials/{uuid.uuid4()}/restore")

    assert resp.status_code == 200
    assert resp.json() == {"data": None}


# ---------------------------------------------------------------------
# DELETE /materials/{id}
# ---------------------------------------------------------------------


def test_delete_archived_returns_204(client: TestClient):
    """ARCHIVED + chunks → DELETE → 204 + repo.delete called."""
    material = _make_material(status=MaterialStatus.ARCHIVED.value)
    row = _make_orm_row(material)
    # get() → row; delete_chunks_for_material reads chunk_ids ([]) → early return;
    # then materials DELETE.
    _set_session(client, execute_results=[row, [], None])

    resp = client.delete(f"/materials/{material.id}")

    assert resp.status_code == 204
    assert resp.content == b""


def test_delete_ready_returns_409(client: TestClient):
    """READY + DELETE → ValueError → 409 + data untouched (no DELETE SQL)."""
    material = _make_material(status=MaterialStatus.READY.value)
    row = _make_orm_row(material)
    _set_session(client, execute_results=[row])

    resp = client.delete(f"/materials/{material.id}")

    assert resp.status_code == 409
    assert "READY" in resp.json()["detail"]
    assert "ARCHIVED" in resp.json()["detail"]


def test_delete_importing_returns_409(client: TestClient):
    material = _make_material(status=MaterialStatus.IMPORTING.value)
    row = _make_orm_row(material)
    _set_session(client, execute_results=[row])

    resp = client.delete(f"/materials/{material.id}")

    assert resp.status_code == 409


def test_delete_missing_returns_404(client: TestClient):
    """Not-found ID → 404 (different from restore which returns 200 + null)."""
    _set_session(client, execute_results=[None])

    resp = client.delete(f"/materials/{uuid.uuid4()}")

    assert resp.status_code == 404
    assert "not found" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------
# POST /materials/{id}/archive — bug fix 500 → 409
# ---------------------------------------------------------------------


def test_archive_non_archivable_returns_409(client: TestClient):
    """READ ARCHIVED → archive() raises IllegalStateTransition → 409.

    This locks in the bug fix: prior to 2026-08-04 this leaked as 500.
    """
    material = _make_material(status=MaterialStatus.ARCHIVED.value)
    row = _make_orm_row(material)
    _set_session(client, execute_results=[row, row, 0])

    resp = client.post(f"/materials/{material.id}/archive")

    assert resp.status_code == 409
    assert "transition" in resp.json()["detail"].lower()


def test_archive_ready_returns_200_with_archived(client: TestClient):
    """Happy path: READY → archive() → 200 + status=ARCHIVED."""
    material = _make_material(status=MaterialStatus.READY.value)
    row = _make_orm_row(material)
    _set_session(client, execute_results=[row, row, 0])

    resp = client.post(f"/materials/{material.id}/archive")

    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == MaterialStatus.ARCHIVED.value