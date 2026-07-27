"""Unit tests for ImportMaterialHandler (T081 / US3).

Uses an in-memory fake repository (Protocol-conforming) and a stub session
that records `add` / `flush` calls — no SQLAlchemy, no DB. Markdown, Web,
and Project import paths are exercised end-to-end.
"""
from __future__ import annotations

import uuid

import pytest

from app.application.commands.import_material import (
    ImportMaterialCommand,
    ImportMaterialHandler,
)
from app.domain.knowledge.material import Material, MaterialChunk
from app.domain.shared.errors import NotFoundError, SecurityError, WebFetchChallengeError

# =====================================================================
# Fakes
# =====================================================================


class _FakeSession:
    """No-op async session — ImportMaterialHandler only calls `flush()` for
    embeddings, and we accept the swallow-on-failure semantics there."""

    async def flush(self) -> None:
        pass


class _FakeRepo:
    def __init__(self) -> None:
        self.materials: dict[uuid.UUID, Material] = {}
        self.chunks: list[MaterialChunk] = []

    async def add(self, material: Material) -> None:
        self.materials[material.id] = material

    async def get(self, material_id: uuid.UUID) -> Material | None:
        return self.materials.get(material_id)

    async def update(self, material: Material) -> None:
        self.materials[material.id] = material

    async def add_chunk(self, chunk: MaterialChunk) -> None:
        self.chunks.append(chunk)


# We can't easily inject the fake repo into ImportMaterialHandler because the
# handler hard-builds `MaterialRepositoryImpl(self._session)`. Instead, we
# monkeypatch the impl constructor to return our fake. This keeps the handler
# code itself simple.


@pytest.fixture
def fake_repo(monkeypatch):
    repo = _FakeRepo()

    def _factory(_session):
        return repo

    monkeypatch.setattr(
        "app.application.commands.import_material.MaterialRepositoryImpl",
        _factory,
    )
    return repo


@pytest.fixture
def session() -> _FakeSession:
    return _FakeSession()


# =====================================================================
# Markdown import
# =====================================================================


async def test_markdown_import_marks_ready_and_persists_chunks(session, fake_repo):
    material = Material(name="doc", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    result = await handler.handle(
        ImportMaterialCommand(
            material_id=material.id,
            payload={"kind": "markdown", "content": "# Title\n\nBody paragraph.\n"},
        )
    )

    assert result.status == "READY"
    assert result.import_error is None
    assert result.payload_cache["kind"] == "markdown"
    assert len(fake_repo.chunks) >= 1
    assert all(c.material_id == material.id for c in fake_repo.chunks)


async def test_markdown_import_with_empty_body_yields_ready_zero_chunks(session, fake_repo):
    material = Material(name="doc", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    result = await handler.handle(
        ImportMaterialCommand(material_id=material.id, payload={"kind": "markdown", "content": ""})
    )

    assert result.status == "READY"
    assert fake_repo.chunks == []


async def test_unknown_payload_kind_marks_failed(session, fake_repo):
    material = Material(name="doc", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    with pytest.raises(ValueError, match="unknown import payload kind"):
        await handler.handle(
            ImportMaterialCommand(material_id=material.id, payload={"kind": "wat"})
        )

    assert fake_repo.materials[material.id].status == "FAILED"
    assert fake_repo.materials[material.id].import_error["code"] == "IMPORT_FAILED"


async def test_missing_material_raises_not_found(session, fake_repo):
    handler = ImportMaterialHandler(session)
    with pytest.raises(NotFoundError) as exc:
        await handler.handle(
            ImportMaterialCommand(
                material_id=uuid.uuid4(),
                payload={"kind": "markdown", "content": "x"},
            )
        )
    assert "not found" in str(exc.value)


# =====================================================================
# Web import (URL safety)
# =====================================================================


async def test_web_import_with_unsafe_url_marks_failed(session, fake_repo):
    material = Material(name="page", material_type="WEB", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    with pytest.raises(SecurityError):
        await handler.handle(
            ImportMaterialCommand(
                material_id=material.id,
                payload={"kind": "web", "url": "http://127.0.0.1/", "allow_private_network": False},
            )
        )

    assert fake_repo.materials[material.id].status == "FAILED"
    assert fake_repo.materials[material.id].import_error["code"] == "SECURITY_ERROR"


async def test_web_import_with_challenge_marks_failed(session, fake_repo):
    """``WebFetchChallengeError`` from ``WebFetcher`` must reach import_error.

    This guards the handler catch-all wiring: the subclass carries the
    ``WEB_FETCH_CHALLENGE`` code via class attr, and the material is flipped
    to ``FAILED`` with the human-readable message so the MaterialDetailView
    Alert renders an actionable hint instead of silently storing the
    verification-page text as content.
    """

    class _FakeWebFetcher:
        async def fetch(self, url: str, *, allow_private_network: bool = False):
            assert url == "https://mp.weixin.qq.com/s/iLPc6v6SF3AirbUhI3O6CA"
            assert allow_private_network is False
            raise WebFetchChallengeError(
                details={
                    "source_url": url,
                    "final_url": url,
                    "matched_keyword": "环境异常",
                    "title": "环境异常",
                    "content_chars": 47,
                    "content_type": "text/html",
                },
            )

    material = Material(name="wechat", material_type="WEB", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session, web_fetcher=_FakeWebFetcher())
    with pytest.raises(WebFetchChallengeError):
        await handler.handle(
            ImportMaterialCommand(
                material_id=material.id,
                payload={
                    "kind": "web",
                    "url": "https://mp.weixin.qq.com/s/iLPc6v6SF3AirbUhI3O6CA",
                    "allow_private_network": False,
                },
            )
        )

    stored = fake_repo.materials[material.id]
    assert stored.status == "FAILED"
    assert stored.import_error["code"] == "WEB_FETCH_CHALLENGE"
    assert "反爬" in stored.import_error["message"]
    assert "Markdown" in stored.import_error["message"]
    assert stored.import_error["details"]["matched_keyword"] == "环境异常"
    # Retry-able: payload_cache is set so the user can re-run later.
    assert stored.payload_cache["kind"] == "web"


# =====================================================================
# Project import
# =====================================================================


async def test_project_import_with_traversal_zip_marks_failed(session, fake_repo, tmp_path):
    import zipfile

    zip_path = tmp_path / "evil.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("../escaped.txt", "bad")
    material = Material(name="proj", material_type="PROJECT", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    with pytest.raises(SecurityError):
        await handler.handle(
            ImportMaterialCommand(
                material_id=material.id,
                payload={"kind": "project", "zip_path": str(zip_path)},
            )
        )

    assert fake_repo.materials[material.id].status == "FAILED"


async def test_project_import_with_clean_zip_succeeds(session, fake_repo, tmp_path):
    import zipfile

    zip_path = tmp_path / "clean.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("main.py", "print('hi')\n")
        zf.writestr("README.md", "# Project\n")
    material = Material(name="proj", material_type="PROJECT", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    result = await handler.handle(
        ImportMaterialCommand(
            material_id=material.id,
            payload={"kind": "project", "zip_path": str(zip_path)},
        )
    )

    assert result.status == "READY"
    assert len(fake_repo.chunks) >= 1
    assert any("print('hi')" in c.content_md for c in fake_repo.chunks)


async def test_payload_cache_is_set_for_retry(session, fake_repo):
    material = Material(name="doc", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    payload = {"kind": "markdown", "content": "Body."}
    handler = ImportMaterialHandler(session)
    await handler.handle(ImportMaterialCommand(material_id=material.id, payload=payload))

    assert fake_repo.materials[material.id].payload_cache == payload
