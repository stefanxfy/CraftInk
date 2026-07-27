"""Unit tests for the Celery import_material worker tasks (Step 9).

The worker is a thin orchestration layer that:
  1. Loads the material from the DB to fetch its cached payload.
  2. Constructs an `ImportMaterialHandler` against the DB session.
  3. Delegates to `ImportMaterialHandler.handle(ImportMaterialCommand(...))`.
  4. On exception, flips the material to FAILED via `_mark_failed_sync`.

We test by monkeypatching the handler so the underlying pipeline never
actually runs. This isolates worker concerns (delegation, failure capture,
tmp file cleanup) from pipeline concerns (which have their own tests).

The worker tasks themselves are synchronous (they call `asyncio.run`
internally to bridge into the async DB session), so the tests are also
synchronous — pytest-asyncio's event loop would conflict with `asyncio.run`.
"""
from __future__ import annotations

import os
import tempfile
import uuid
from typing import Optional

import pytest

from app.domain.knowledge.material import Material
from app.worker.tasks import import_material as worker


# -------- pipeline mocks --------


class _PipelineOK:
    """Simulates a successful ImportMaterialHandler."""

    def __init__(self):
        self.calls: list = []

    async def handle(self, command):
        self.calls.append(command)
        return None


class _PipelineFails(_PipelineOK):
    async def handle(self, command):
        self.calls.append(command)
        raise RuntimeError("boom from pipeline")


class _FakeRepo:
    """MaterialRepositoryImpl fake that returns a single material with a
    pre-baked `payload_cache` and never touches the DB."""

    def __init__(self, payload: Optional[dict] = None, missing: bool = False):
        self._payload = payload or {"kind": "markdown", "content": "# hi\n\nbody"}
        self._missing = missing
        self.materials: dict[uuid.UUID, Material] = {}

    async def get(self, material_id: uuid.UUID) -> Material | None:
        if self._missing:
            return None
        if material_id not in self.materials:
            self.materials[material_id] = Material(
                id=material_id,
                name="Test Material",
                material_type="MARKDOWN",
                status="IMPORTING",
                payload_cache=self._payload,
            )
        return self.materials[material_id]


class _FakeSessionCM:
    """`async with transaction() as session:` returns a no-op session."""

    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _transaction_cm():
    return _FakeSessionCM()


# -------- fixtures --------


@pytest.fixture
def fake_repo(monkeypatch):
    repo = _FakeRepo()

    def _factory(_session):
        return repo

    monkeypatch.setattr(
        "app.adapters.persistence.knowledge_repository.MaterialRepositoryImpl",
        _factory,
    )
    return repo


@pytest.fixture
def missing_repo(monkeypatch):
    repo = _FakeRepo(missing=True)

    def _factory(_session):
        return repo

    monkeypatch.setattr(
        "app.adapters.persistence.knowledge_repository.MaterialRepositoryImpl",
        _factory,
    )
    return repo


@pytest.fixture
def fake_pipeline_ok(monkeypatch):
    pipeline = _PipelineOK()

    def _factory(_session):
        return pipeline

    # Patch in BOTH modules: the worker module holds a direct reference to
    # `ImportMaterialHandler` (via `from … import`), and the source module's
    # attribute is what other call sites (e.g. retry_import) bind against.
    monkeypatch.setattr(
        "app.application.commands.import_material.ImportMaterialHandler",
        _factory,
    )
    monkeypatch.setattr(
        "app.worker.tasks.import_material.ImportMaterialHandler",
        _factory,
    )
    return pipeline


@pytest.fixture
def fake_pipeline_fail(monkeypatch):
    pipeline = _PipelineFails()

    def _factory(_session):
        return pipeline

    monkeypatch.setattr(
        "app.application.commands.import_material.ImportMaterialHandler",
        _factory,
    )
    monkeypatch.setattr(
        "app.worker.tasks.import_material.ImportMaterialHandler",
        _factory,
    )
    return pipeline


@pytest.fixture
def fake_transaction(monkeypatch):
    monkeypatch.setattr(
        "app.worker.tasks.import_material.transaction",
        _transaction_cm,
    )


# -------- task bodies --------


def test_markdown_task_returns_ready_on_success(
    fake_repo, fake_pipeline_ok, fake_transaction
):
    result = worker.import_markdown_material(
        material_id=str(uuid.uuid4()), markdown="# hi\n\nbody"
    )
    assert result["status"] == "READY"
    assert result["material_id"]
    # Handler received exactly one ImportMaterialCommand with the cached payload.
    assert len(fake_pipeline_ok.calls) == 1
    assert fake_pipeline_ok.calls[0].payload == {"kind": "markdown", "content": "# hi\n\nbody"}


def test_markdown_task_returns_failed_on_pipeline_error(
    fake_repo, fake_pipeline_fail, fake_transaction, monkeypatch
):
    # Avoid the real mark_failed_sync path (which needs a DB); monkeypatch it.
    mark_calls: list = []
    monkeypatch.setattr(
        worker, "_mark_failed_sync", lambda mid, msg: mark_calls.append((mid, msg))
    )
    result = worker.import_markdown_material(
        material_id=str(uuid.uuid4()), markdown="x"
    )
    assert result["status"] == "FAILED"
    assert "boom from pipeline" in result["error"]
    assert len(mark_calls) == 1


def test_web_task_delegates_to_pipeline(
    fake_repo, fake_pipeline_ok, fake_transaction
):
    result = worker.import_web_material(
        material_id=str(uuid.uuid4()),
        source_url="https://example.com",
        allow_private_network=False,
    )
    assert result["status"] == "READY"
    assert len(fake_pipeline_ok.calls) == 1


def test_web_task_returns_failed_on_pipeline_error(
    fake_repo, fake_pipeline_fail, fake_transaction, monkeypatch
):
    mark_calls: list = []
    monkeypatch.setattr(
        worker, "_mark_failed_sync", lambda mid, msg: mark_calls.append((mid, msg))
    )
    result = worker.import_web_material(
        material_id=str(uuid.uuid4()),
        source_url="https://example.com",
        allow_private_network=False,
    )
    assert result["status"] == "FAILED"
    assert len(mark_calls) == 1


def test_project_task_returns_ready_on_success(
    fake_repo, fake_pipeline_ok, fake_transaction
):
    # Stage a real temp file so we can verify cleanup.
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp.write(b"PK fake zip bytes")
    tmp.close()
    try:
        result = worker.import_project_material(
            material_id=str(uuid.uuid4()), zip_path=tmp.name
        )
        assert result["status"] == "READY"
        assert not os.path.exists(tmp.name)  # cleanup ran
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def test_project_task_cleans_up_zip_even_when_pipeline_fails(
    fake_repo, fake_pipeline_fail, fake_transaction, monkeypatch
):
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp.write(b"PK fake")
    tmp.close()
    monkeypatch.setattr(worker, "_mark_failed_sync", lambda *a, **k: None)
    try:
        result = worker.import_project_material(
            material_id=str(uuid.uuid4()), zip_path=tmp.name
        )
        assert result["status"] == "FAILED"
        # Best-effort cleanup must still run on the failure path.
        assert not os.path.exists(tmp.name)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def test_project_task_handles_missing_zip_without_crashing(
    fake_repo, fake_pipeline_fail, fake_transaction, monkeypatch
):
    monkeypatch.setattr(worker, "_mark_failed_sync", lambda *a, **k: None)
    result = worker.import_project_material(
        material_id=str(uuid.uuid4()), zip_path="/nonexistent/path.zip"
    )
    assert result["status"] == "FAILED"
    # No exception leaks to the caller.
    assert "error" in result


def test_task_fails_when_material_missing(missing_repo, fake_transaction, monkeypatch):
    monkeypatch.setattr(worker, "_mark_failed_sync", lambda *a, **k: None)
    result = worker.import_markdown_material(
        material_id=str(uuid.uuid4()), markdown="x"
    )
    assert result["status"] == "FAILED"
    assert "not found" in result["error"]


def test_mark_failed_sync_swallows_exceptions(monkeypatch):
    """If both the pipeline and the rescue path fail, the worker must not
    raise — Celery would otherwise drop the message without a status update."""

    class _RaisingRepo:
        async def get(self, _mid):
            raise RuntimeError("db is down")

        async def update(self, _m):
            raise RuntimeError("db is down")

    monkeypatch.setattr(
        "app.adapters.persistence.knowledge_repository.MaterialRepositoryImpl",
        lambda _session: _RaisingRepo(),
    )
    # Should not raise even though the repo raises on every call.
    worker._mark_failed_sync(str(uuid.uuid4()), "boom")