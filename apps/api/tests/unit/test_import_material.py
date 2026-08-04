"""Unit tests for ImportMaterialHandler (T081 / US3).

Uses an in-memory fake repository (Protocol-conforming) and a stub session
that records `add` / `flush` calls — no SQLAlchemy, no DB. Markdown, Web,
Project, Code, and PDF import paths are exercised end-to-end.
"""
from __future__ import annotations

import base64
import uuid

import pytest

from app.application.commands.import_material import (
    ImportMaterialCommand,
    ImportMaterialHandler,
)
from app.domain.knowledge.material import Material, MaterialChunk
from app.domain.shared.errors import (
    NotFoundError,
    SecurityError,
    ValidationError,
    WebFetchChallengeError,
)

# =====================================================================
# Fakes
# =====================================================================


class _FakeSession:
    """No-op async session.

    Phase B (``_persist_embedding``) now requires ``add()`` + ``flush()`` and
    fails loud on any ORM error — so the fake must accept the embedding
    insert too. We don't actually persist anything (the test only asserts
    on ``repo.chunks``), so no-op is fine.
    """

    def __init__(self) -> None:
        self.added: list = []

    def add(self, obj) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        pass


class _FakeRepo:
    def __init__(self) -> None:
        self.materials: dict[uuid.UUID, Material] = {}
        self.chunks: list[MaterialChunk] = []
        # Phase B / B6.1: BM25 inverted-index writes per (chunk_id, tokens).
        # Tests don't assert on the inverted index content — only on the
        # chunks/embeddings path — so this is just a record-and-forget mock.
        self.bm25_writes: list[tuple[uuid.UUID, list[str]]] = []

    async def add(self, material: Material) -> None:
        self.materials[material.id] = material

    async def get(self, material_id: uuid.UUID) -> Material | None:
        return self.materials.get(material_id)

    async def update(self, material: Material) -> None:
        self.materials[material.id] = material

    async def add_chunk(self, chunk: MaterialChunk) -> None:
        self.chunks.append(chunk)

    async def add_bm25_terms(self, chunk_id: uuid.UUID, tokens: list[str]) -> None:
        self.bm25_writes.append((chunk_id, tokens))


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
# Code import (Phase A3 + A5 routing)
# =====================================================================


async def test_code_import_python_produces_per_function_chunks(session, fake_repo):
    """Source-code payload → ``TreeSitterParser`` → one chunk per
    top-level function (metadata carries the symbol info the retrieval
    layer relies on)."""
    material = Material(name="greeter.py", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    result = await handler.handle(
        ImportMaterialCommand(
            material_id=material.id,
            payload={
                "kind": "code",
                "file_path": "src/greeter.py",
                "content": "def hello(name):\n    return f'hi {name}'\n",
            },
        )
    )

    assert result.status == "READY"
    assert len(fake_repo.chunks) == 1
    chunk = fake_repo.chunks[0]
    assert "hello" in chunk.content_md
    assert chunk.chunk_metadata["file_path"] == "src/greeter.py"
    assert chunk.chunk_metadata["language"] == "python"
    assert chunk.chunk_metadata["symbol_name"] == "hello"
    assert chunk.chunk_metadata["symbol_kind"] == "function_definition"


async def test_code_import_unknown_extension_yields_ready_zero_chunks(
    session, fake_repo
):
    """An unsupported extension is a no-op (TreeSitterParser returns
    ``[]``). Material still becomes READY so the user gets honest
    'imported 0 chunks' feedback rather than a confusing failure."""
    material = Material(name="unknown.xyz", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    result = await handler.handle(
        ImportMaterialCommand(
            material_id=material.id,
            payload={
                "kind": "code",
                "file_path": "src/foo.xyz",
                "content": "irrelevant",
            },
        )
    )

    assert result.status == "READY"
    assert fake_repo.chunks == []


async def test_code_import_multi_function_emits_multiple_chunks(session, fake_repo):
    src = (
        "def alpha():\n    return 1\n\n"
        "def beta():\n    return 2\n\n"
        "def gamma():\n    return 3\n"
    )
    material = Material(name="m.py", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    await handler.handle(
        ImportMaterialCommand(
            material_id=material.id,
            payload={"kind": "code", "file_path": "m.py", "content": src},
        )
    )

    assert len(fake_repo.chunks) == 3
    names = [c.chunk_metadata["symbol_name"] for c in fake_repo.chunks]
    assert names == ["alpha", "beta", "gamma"]
    assert [c.ordinal for c in fake_repo.chunks] == [0, 1, 2]


# =====================================================================
# PDF import (Phase A4 + A5 routing)
# =====================================================================


async def test_pdf_import_routes_through_markitdown_then_markdown_parser(
    session, fake_repo,
):
    """PDF bytes → ``MarkitdownParser.convert`` → ``MarkdownParser.parse``.
    The real chain is tested in ``test_markitdown_parser.py``; here we
    only need to verify the handler dispatches and binds material_id.

    Inject a fake ``MarkitdownParser`` so the test stays hermetic (no
    pdfminer parsing)."""
    from app.adapters.knowledge.markitdown_parser import MarkitdownParser

    class _FakeMarkitdown:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def convert(self, file_bytes: bytes, file_ext: str) -> str:
            self.calls.append({"ext": file_ext, "n_bytes": len(file_bytes)})
            # Pretend markitdown extracted a one-section PDF.
            return "# Extracted Title\n\nFirst paragraph.\n\nSecond paragraph.\n"

    fake_md = _FakeMarkitdown()
    material = Material(name="doc.pdf", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session, markitdown_parser=fake_md)
    result = await handler.handle(
        ImportMaterialCommand(
            material_id=material.id,
            payload={
                "kind": "pdf",
                "file_name": "report.pdf",
                "content_b64": base64.b64encode(b"%PDF-1.4 fake").decode("ascii"),
            },
        )
    )

    assert result.status == "READY"
    assert len(fake_md.calls) == 1
    assert fake_md.calls[0]["ext"] == ".pdf"
    assert fake_md.calls[0]["n_bytes"] == len(b"%PDF-1.4 fake")
    # MarkdownParser should have produced ≥ 1 chunk.
    assert len(fake_repo.chunks) >= 1
    assert all(c.material_id == material.id for c in fake_repo.chunks)


async def test_pdf_import_rejects_missing_content(session, fake_repo):
    material = Material(name="empty.pdf", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    with pytest.raises(ValidationError):
        await handler.handle(
            ImportMaterialCommand(
                material_id=material.id,
                payload={"kind": "pdf", "file_name": "empty.pdf"},
            )
        )
    assert fake_repo.materials[material.id].status == "FAILED"
    assert fake_repo.materials[material.id].import_error["code"] == "VALIDATION_ERROR"


async def test_pdf_import_rejects_invalid_base64(session, fake_repo):
    material = Material(name="bad.pdf", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session)
    with pytest.raises(ValidationError):
        await handler.handle(
            ImportMaterialCommand(
                material_id=material.id,
                payload={
                    "kind": "pdf",
                    "file_name": "bad.pdf",
                    "content_b64": "###NOT_BASE64###",
                },
            )
        )
    assert fake_repo.materials[material.id].status == "FAILED"


async def test_pdf_import_extension_inferred_from_filename(session, fake_repo):
    """The ``file_ext`` passed to ``MarkitdownParser.convert`` comes
    from the filename's suffix (not hardcoded ``.pdf``) so a future
    DOCX / PPTX expansion can route by extension."""
    from app.adapters.knowledge.markitdown_parser import MarkitdownParser

    class _FakeMarkitdown:
        def __init__(self) -> None:
            self.last_ext: str = ""

        def convert(self, file_bytes: bytes, file_ext: str) -> str:
            self.last_ext = file_ext
            return ""

    fake_md = _FakeMarkitdown()
    material = Material(name="thing", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    handler = ImportMaterialHandler(session, markitdown_parser=fake_md)
    await handler.handle(
        ImportMaterialCommand(
            material_id=material.id,
            payload={
                "kind": "pdf",
                "file_name": "report.PDF",  # uppercase ext
                "content_b64": base64.b64encode(b"x").decode("ascii"),
            },
        )
    )
    assert fake_md.last_ext == ".pdf"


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


async def test_embedding_failure_marks_material_failed_and_reraises(session, fake_repo):
    """T1 / 完成定义⑤: an embedder that raises must NOT be silently
    swallowed — the material flips to FAILED and the exception propagates
    so the worker boundary sees a real failure (not a silently-dropped
    chunk). Guards against someone re-adding a ``try/except pass``."""
    material = Material(name="doc", material_type="MARKDOWN", status="IMPORTING")
    await fake_repo.add(material)

    class _BoomEmbedder:
        model_name = "boom"
        dimension = 1024

        def embed(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError("simulated embedder outage")

    handler = ImportMaterialHandler(session, embedder=_BoomEmbedder())
    with pytest.raises(RuntimeError, match="simulated embedder outage"):
        await handler.handle(
            ImportMaterialCommand(
                material_id=material.id,
                payload={"kind": "markdown", "content": "# T\n\nbody text here.\n"},
            )
        )
    stored = fake_repo.materials[material.id]
    assert stored.status == "FAILED"
    assert stored.import_error["code"] == "IMPORT_FAILED"
