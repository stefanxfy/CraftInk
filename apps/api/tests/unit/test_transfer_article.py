"""Unit tests for TransferArticleToKnowledgeHandler (T083 / US3 / FR-007).

Validates: rejection of non-COMPLETED versions, default reject conflict
policy, replace cascade, rename suffixing, and source_task_id tracking.

The handler queries ArticleVersionORM + ParagraphORM via SQLAlchemy, so
we monkeypatch the SQLAlchemy query path to return hand-built rows.
"""
from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.application.commands.transfer_article import (
    TransferArticleToKnowledgeCommand,
    TransferArticleToKnowledgeHandler,
)
from app.domain.knowledge.material import Material
from app.domain.shared.errors import ConflictError, NotFoundError


class _FakeParagraphRow:
    def __init__(self, content_md: str, ordinal: int) -> None:
        self.content_md = content_md
        self.ordinal = ordinal


class _FakeVersionRow:
    def __init__(self, version_id: uuid.UUID, task_id: uuid.UUID, status: str) -> None:
        self.id = version_id
        self.task_id = task_id
        self.status = status


class _FakeSession:
    """Records add() calls; supports fetch_version + fetch_paragraphs via
    injected return values."""

    def __init__(self, *, version=None, paragraphs=None) -> None:
        self._version = version
        self._paragraphs = paragraphs or []

    async def flush(self) -> None:
        pass


@pytest.fixture
def fake_repo(monkeypatch):
    repo = _FakeMaterials()

    def _factory(_session):
        return repo

    monkeypatch.setattr(
        "app.application.commands.transfer_article.MaterialRepositoryImpl",
        _factory,
    )
    return repo


class _FakeMaterials:
    def __init__(self) -> None:
        self.materials: dict[uuid.UUID, Material] = {}
        self.by_name: dict[tuple, uuid.UUID] = {}
        self.chunks: list = []
        self.deleted: list[uuid.UUID] = []

    async def add(self, material: Material) -> None:
        self.materials[material.id] = material
        key = (material.directory_id, material.name)
        self.by_name[key] = material.id

    async def get(self, material_id: uuid.UUID) -> Material | None:
        return self.materials.get(material_id)

    async def update(self, material: Material) -> None:
        self.materials[material.id] = material

    async def delete(self, material_id: uuid.UUID) -> None:
        self.deleted.append(material_id)
        self.materials.pop(material_id, None)
        # Also drop from by_name index
        for key, mid in list(self.by_name.items()):
            if mid == material_id:
                self.by_name.pop(key)

    async def find_by_name_in_directory(self, directory_id, name):
        mid = self.by_name.get((directory_id, name))
        return self.materials.get(mid) if mid else None

    async def add_chunk(self, chunk) -> None:
        self.chunks.append(chunk)


def _patch_fetch(monkeypatch, version=None, paragraphs=None):
    from app.application.commands import transfer_article as mod

    async def _fetch_version(self, version_id):
        if version is None:
            raise NotFoundError(f"article version {version_id} not found")
        return version

    async def _fetch_version_body(self, version_id):
        return "\n\n".join(p.content_md for p in (paragraphs or []))

    monkeypatch.setattr(
        mod.TransferArticleToKnowledgeHandler,
        "_fetch_version",
        _fetch_version,
    )
    monkeypatch.setattr(
        mod.TransferArticleToKnowledgeHandler,
        "_fetch_version_body",
        _fetch_version_body,
    )


async def test_transfer_missing_version_raises_not_found(fake_repo, monkeypatch):
    _patch_fetch(monkeypatch, version=None, paragraphs=None)
    handler = TransferArticleToKnowledgeHandler(_FakeSession())
    with pytest.raises(NotFoundError):
        await handler.handle(
            TransferArticleToKnowledgeCommand(
                article_version_id=uuid.uuid4(),
                material_name="x",
            )
        )


async def test_transfer_non_completed_version_rejected(fake_repo, monkeypatch):
    version = _FakeVersionRow(uuid.uuid4(), uuid.uuid4(), status="DRAFT")
    _patch_fetch(monkeypatch, version=version, paragraphs=[_FakeParagraphRow("Body", 0)])
    handler = TransferArticleToKnowledgeHandler(_FakeSession())
    with pytest.raises(ConflictError):
        await handler.handle(
            TransferArticleToKnowledgeCommand(
                article_version_id=version.id,
                material_name="x",
            )
        )


async def test_transfer_empty_paragraphs_rejected(fake_repo, monkeypatch):
    version = _FakeVersionRow(uuid.uuid4(), uuid.uuid4(), status="COMPLETED")
    _patch_fetch(monkeypatch, version=version, paragraphs=[])
    handler = TransferArticleToKnowledgeHandler(_FakeSession())
    with pytest.raises(ConflictError):
        await handler.handle(
            TransferArticleToKnowledgeCommand(
                article_version_id=version.id,
                material_name="x",
            )
        )


async def test_transfer_happy_path(fake_repo, monkeypatch):
    task_id = uuid.uuid4()
    version = _FakeVersionRow(uuid.uuid4(), task_id, status="COMPLETED")
    _patch_fetch(
        monkeypatch,
        version=version,
        paragraphs=[_FakeParagraphRow("Para 1", 0), _FakeParagraphRow("Para 2", 1)],
    )
    handler = TransferArticleToKnowledgeHandler(_FakeSession())
    material = await handler.handle(
        TransferArticleToKnowledgeCommand(
            article_version_id=version.id,
            material_name="My Notes",
            tags=["imported"],
        )
    )

    assert material.name == "My Notes"
    assert material.material_type == "MARKDOWN"
    assert material.status == "READY"
    assert material.source_task_id == task_id
    assert material.tags == ["imported"]
    assert "Para 1" in material.payload_cache["content"]


async def test_transfer_default_reject_policy_blocks_name_conflict(fake_repo, monkeypatch):
    version = _FakeVersionRow(uuid.uuid4(), uuid.uuid4(), status="COMPLETED")
    _patch_fetch(monkeypatch, version=version, paragraphs=[_FakeParagraphRow("x", 0)])

    existing = Material(name="Dup", material_type="MARKDOWN", status="READY")
    await fake_repo.add(existing)

    handler = TransferArticleToKnowledgeHandler(_FakeSession())
    with pytest.raises(ConflictError) as exc:
        await handler.handle(
            TransferArticleToKnowledgeCommand(
                article_version_id=version.id,
                material_name="Dup",
            )
        )
    assert exc.value.code == "CONFLICT"


async def test_transfer_replace_policy_overwrites(fake_repo, monkeypatch):
    version = _FakeVersionRow(uuid.uuid4(), uuid.uuid4(), status="COMPLETED")
    _patch_fetch(monkeypatch, version=version, paragraphs=[_FakeParagraphRow("New body", 0)])

    existing = Material(name="Dup", material_type="MARKDOWN", status="READY")
    await fake_repo.add(existing)

    handler = TransferArticleToKnowledgeHandler(_FakeSession())
    new_material = await handler.handle(
        TransferArticleToKnowledgeCommand(
            article_version_id=version.id,
            material_name="Dup",
            conflict_policy="replace",
        )
    )
    assert new_material.id != existing.id
    assert existing.id in fake_repo.deleted


async def test_transfer_rename_policy_appends_suffix(fake_repo, monkeypatch):
    version = _FakeVersionRow(uuid.uuid4(), uuid.uuid4(), status="COMPLETED")
    _patch_fetch(monkeypatch, version=version, paragraphs=[_FakeParagraphRow("x", 0)])

    a = Material(name="Notes", material_type="MARKDOWN", status="READY")
    await fake_repo.add(a)
    b = Material(name="Notes (2)", material_type="MARKDOWN", status="READY")
    await fake_repo.add(b)

    handler = TransferArticleToKnowledgeHandler(_FakeSession())
    material = await handler.handle(
        TransferArticleToKnowledgeCommand(
            article_version_id=version.id,
            material_name="Notes",
            conflict_policy="rename",
        )
    )
    assert material.name == "Notes (3)"


async def test_transfer_rename_policy_finds_free_suffix_when_first_clash_is_replaced(
    fake_repo, monkeypatch
):
    version = _FakeVersionRow(uuid.uuid4(), uuid.uuid4(), status="COMPLETED")
    _patch_fetch(monkeypatch, version=version, paragraphs=[_FakeParagraphRow("x", 0)])

    a = Material(name="Notes", material_type="MARKDOWN", status="READY")
    await fake_repo.add(a)

    handler = TransferArticleToKnowledgeHandler(_FakeSession())
    material = await handler.handle(
        TransferArticleToKnowledgeCommand(
            article_version_id=version.id,
            material_name="Notes",
            conflict_policy="rename",
        )
    )
    # Only "Notes" exists; rename picks "Notes (2)" immediately.
    assert material.name == "Notes (2)"