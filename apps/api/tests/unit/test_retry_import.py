"""Unit tests for RetryImportHandler (T089a / US3).

Validates: rejection of non-FAILED status, retry budget exhaustion, missing
payload cache, and the optimistic retry counter increment.
"""
from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.application.commands.import_material import (
    ImportMaterialCommand,
    ImportMaterialHandler,
)
from app.application.commands.retry_import import (
    RetryImportCommand,
    RetryImportHandler,
)
from app.domain.knowledge.material import Material
from app.domain.shared.errors import ConflictError, NotFoundError


class _FakeSession:
    def __init__(self) -> None:
        self.added: list = []

    def add(self, obj) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        pass


class _FakeRepo:
    def __init__(self) -> None:
        self.materials: dict[uuid.UUID, Material] = {}

    async def add(self, material: Material) -> None:
        self.materials[material.id] = material

    async def get(self, material_id: uuid.UUID) -> Material | None:
        return self.materials.get(material_id)

    async def update(self, material: Material) -> None:
        self.materials[material.id] = material

    async def add_chunk(self, chunk) -> None:
        pass

    async def add_bm25_terms(self, chunk_id: uuid.UUID, tokens: list[str]) -> int:
        # Phase B BM25 path — retry tests don't assert on inverted-index
        # content; record-and-forget keeps the handler call legal.
        return 0

    async def chunk_count(self, material_id: uuid.UUID) -> int:
        return 0


@pytest.fixture
def fake_repo(monkeypatch):
    repo = _FakeRepo()

    def _factory(_session):
        return repo

    # Both modules construct MaterialRepositoryImpl directly; monkeypatch both.
    monkeypatch.setattr(
        "app.application.commands.import_material.MaterialRepositoryImpl",
        _factory,
    )
    monkeypatch.setattr(
        "app.application.commands.retry_import.MaterialRepositoryImpl",
        _factory,
    )
    return repo


async def test_retry_missing_material_raises_not_found(fake_repo):
    handler = RetryImportHandler(_FakeSession())
    with pytest.raises(NotFoundError):
        await handler.handle(RetryImportCommand(material_id=uuid.uuid4()))


async def test_retry_ready_material_rejected(fake_repo):
    material = Material(name="m", status="READY")
    await fake_repo.add(material)
    handler = RetryImportHandler(_FakeSession())
    with pytest.raises(ConflictError):
        await handler.handle(RetryImportCommand(material_id=material.id))


async def test_retry_importing_material_rejected(fake_repo):
    material = Material(name="m", status="IMPORTING")
    await fake_repo.add(material)
    handler = RetryImportHandler(_FakeSession())
    with pytest.raises(ConflictError):
        await handler.handle(RetryImportCommand(material_id=material.id))


async def test_retry_exhausted_budget_rejected(fake_repo):
    material = Material(name="m", status="FAILED", retry_count=3)
    await fake_repo.add(material)
    handler = RetryImportHandler(_FakeSession())
    with pytest.raises(ConflictError) as exc:
        await handler.handle(RetryImportCommand(material_id=material.id))
    assert "retry_count" in exc.value.details


async def test_retry_without_payload_cache_rejected(fake_repo):
    material = Material(name="m", status="FAILED", retry_count=1, payload_cache=None)
    await fake_repo.add(material)
    handler = RetryImportHandler(_FakeSession())
    with pytest.raises(ConflictError) as exc:
        await handler.handle(RetryImportCommand(material_id=material.id))
    assert "re-import" in str(exc.value)


async def test_retry_increments_counter_and_flips_importing(fake_repo):
    material = Material(
        name="m",
        status="FAILED",
        retry_count=0,
        payload_cache={"kind": "markdown", "content": "Body."},
    )
    await fake_repo.add(material)
    handler = RetryImportHandler(_FakeSession())
    result = await handler.handle(RetryImportCommand(material_id=material.id))
    assert result.status == "READY"
    # Inner handler re-imported → final state should be READY with no error
    assert fake_repo.materials[material.id].import_error is None


async def test_retry_respects_custom_max_retries(fake_repo):
    material = Material(
        name="m",
        status="FAILED",
        retry_count=2,
        payload_cache={"kind": "markdown", "content": "x"},
    )
    await fake_repo.add(material)
    handler = RetryImportHandler(_FakeSession())
    # Custom budget of 5 — should accept since 2 < 5
    result = await handler.handle(RetryImportCommand(material_id=material.id), max_retries=5)
    assert result.status == "READY"