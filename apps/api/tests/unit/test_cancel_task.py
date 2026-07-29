"""Unit tests for CancelTaskHandler (US4 / T094 / FR-021).

Each test wires in-memory fakes for the task / run repos, the event
store, and the publisher. The Celery app's ``control.revoke`` is patched
directly on the imported ``celery_app`` object so we never need a real
broker.

The ``publish_task_event`` seam is exercised by registering a fake
module under ``app.infrastructure.events.publish`` via ``sys.modules`` —
this mirrors how production code imports it and gives us a clean way to
capture envelopes (the same trick was used for Step 1; Step 3 left it
in place because it's clearer than spy-patching the helper).
"""
from __future__ import annotations

import asyncio
import sys
import types
import uuid
from typing import Any

import pytest

from app.adapters.events.envelope import TaskEventEnvelope
from app.application.commands.cancel_task import (
    CancelTaskCommand,
    CancelTaskHandler,
)
from app.domain.shared.errors import ConflictError, NotFoundError
from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import TaskRun


# ------------------------------------------------------------------
# in-memory fakes
# ------------------------------------------------------------------

class _FakeTaskRepo:
    def __init__(self, task: ArticleTask | None = None) -> None:
        self._task = task

    async def add(self, task: ArticleTask) -> None:
        self._task = task

    async def get(self, task_id: uuid.UUID) -> ArticleTask | None:
        return self._task if self._task and self._task.id == task_id else None

    async def update(self, task: ArticleTask) -> None:
        self._task = task

    async def list_by_status(self, status: str, limit: int = 50, offset: int = 0) -> list[ArticleTask]:
        return [self._task] if self._task and self._task.status == status else []


class _FakeRunRepo:
    def __init__(self, run: TaskRun | None = None) -> None:
        self._run = run

    async def add(self, run: TaskRun) -> None:
        self._run = run

    async def get(self, run_id: uuid.UUID) -> TaskRun | None:
        return self._run if self._run and self._run.id == run_id else None

    async def latest_for_task(self, task_id: uuid.UUID) -> TaskRun | None:
        return self._run if self._run and self._run.task_id == task_id else None

    async def list_for_task(self, task_id: uuid.UUID) -> list[TaskRun]:
        return [self._run] if self._run and self._run.task_id == task_id else []

    async def update(self, run: TaskRun) -> None:
        self._run = run


class _FakeEventStore:
    """Records every append and assigns a synthetic sequence."""

    def __init__(self) -> None:
        self.appends: list[dict[str, Any]] = []
        self._next_seq = 1

    async def append(self, *, task_id, run_id, type_, payload) -> TaskEventEnvelope:
        env = TaskEventEnvelope(
            event_id=str(uuid.uuid4()),
            task_id=str(task_id),
            run_id=str(run_id) if run_id else None,
            type=type_,
            sequence=self._next_seq,
            occurred_at="2099-01-01T00:00:00+00:00",
            payload=dict(payload or {}),
        )
        self._next_seq += 1
        self.appends.append(
            {
                "task_id": task_id,
                "run_id": run_id,
                "type_": type_,
                "payload": payload,
                "envelope": env,
            }
        )
        return env

    async def query(self, task_id, *, since=0, limit=1000):
        return []


class _FakePublisher:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, topic: str, envelope: dict[str, Any]) -> None:
        self.calls.append((topic, envelope))


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _make_task(status: str = "QUEUED") -> ArticleTask:
    t = ArticleTask(
        topic="Cancel me",
        max_reflection_rounds=2,
        web_search_enabled=False,
        use_knowledge_base=True,
        selected_material_ids=[],
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
    )
    if status == "QUEUED":
        t.submit_to_queue()
    elif status == "RUNNING":
        t.submit_to_queue()
        t.start()
    elif status in ("COMPLETED", "FAILED"):
        # RUNNING cannot reach COMPLETED/FAILED via the state machine
        # transitions in our test scenario; slide the status field
        # directly. Real production transitions go through other domain
        # methods that reflect().
        t.submit_to_queue()
        t.start()
        t.status = status
    elif status == "CANCELLED":
        t.submit_to_queue()
        t.cancel()
    return t


def _make_run(task_id: uuid.UUID, status: str = "QUEUED", celery_task_id: str | None = None) -> TaskRun:
    r = TaskRun(task_id=task_id, run_index=1, status="QUEUED", celery_task_id=celery_task_id)
    if status == "RUNNING":
        r.start()
    elif status == "COMPLETED":
        r.start()
        r.complete()
    elif status == "CANCELLED":
        r.cancel()
    elif status == "FAILED":
        r.start()
        r.fail(code="E", message="x")
    return r


@pytest.fixture
def fake_celery_control(monkeypatch):
    """Replace ``celery_app.control.revoke`` with a recording fake."""
    from app.infrastructure.celery.app import celery_app

    calls: list[dict[str, Any]] = []

    class _FakeControl:
        def revoke(self, task_id: str, **kwargs: Any) -> None:
            calls.append({"task_id": task_id, **kwargs})

    monkeypatch.setattr(celery_app, "control", _FakeControl())
    return calls


@pytest.fixture
def fake_publisher_emit(monkeypatch):
    """Install a fake publish_task_event helper module so we capture
    envelopes that the cancel handler emits. The fake simply records the
    envelope and returns it unchanged. The handler hits our fake end
    (before a real publisher or store) by passing publisher=None to the
    helper, which falls through to the default singleton — but that
    default singleton would do nothing observable in this test run. By
    *also* wiring an EventStore + providing explicit publisher override,
    we exercise the full happy-path plumbing without touching any real
    sink.
    """
    captured: list[dict[str, Any]] = []

    async def _publish(envelope, *, event_store, publisher=None):
        captured.append(
            {
                "envelope": envelope,
                "publisher_passed": publisher is not None,
                "store_passed": event_store is not None,
            }
        )
        # Mutate envelope.sequence so the handler sees the canonical value.
        object.__setattr__(envelope, "sequence", 1)
        return envelope

    fake_mod = types.ModuleType("app.infrastructure.events.publish")
    fake_mod.publish_task_event = _publish  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.infrastructure.events.publish", fake_mod)
    return captured


# ------------------------------------------------------------------
# Tests
# ------------------------------------------------------------------

def _build_handler(task, run, store=None, publisher=None):
    return CancelTaskHandler(
        _FakeTaskRepo(task), _FakeRunRepo(run), store or _FakeEventStore(), publisher=publisher
    )


def test_cancel_pending_run_marks_task_and_run_cancelled(fake_celery_control, fake_publisher_emit):
    task = _make_task("QUEUED")
    task_id = task.id
    run = _make_run(task_id, "QUEUED", celery_task_id=None)

    cancelled = asyncio.run(_build_handler(task, run).handle(CancelTaskCommand(task_id=task_id)))

    assert cancelled.status == "CANCELLED"
    assert run.status == "CANCELLED"
    assert fake_celery_control == []  # no celery_task_id → no revoke
    assert len(fake_publisher_emit) == 1


def test_cancel_running_run_revokes_celery(fake_celery_control, fake_publisher_emit):
    task = _make_task("RUNNING")
    task_id = task.id
    celery_id = "celery-uuid-abc-123"
    run = _make_run(task_id, "RUNNING", celery_task_id=celery_id)

    asyncio.run(_build_handler(task, run).handle(CancelTaskCommand(task_id=task_id, reason="user hit cancel")))

    assert task.status == "CANCELLED"
    assert run.status == "CANCELLED"
    # Exactly one revoke with the configured id and our standard kwargs.
    assert len(fake_celery_control) == 1
    assert fake_celery_control[0]["task_id"] == celery_id
    assert fake_celery_control[0]["terminate"] is True
    assert fake_celery_control[0]["signal"] == "SIGTERM"
    # Event was emitted; reason is in payload.
    assert len(fake_publisher_emit) == 1
    envelope = fake_publisher_emit[0]["envelope"]
    assert envelope.type == "TASK_CANCELLED"
    assert str(envelope.task_id) == str(task_id)
    assert envelope.payload["reason"] == "user hit cancel"
    assert envelope.payload["celery_revoked"] is True
    assert envelope.payload["task_status"] == "CANCELLED"


def test_cancel_terminal_task_raises_conflict(fake_celery_control, fake_publisher_emit):
    task = _make_task("CANCELLED")
    task_id = task.id
    run = _make_run(task_id, "CANCELLED", celery_task_id=None)

    handler = _build_handler(task, run)

    with pytest.raises(ConflictError) as excinfo:
        asyncio.run(handler.handle(CancelTaskCommand(task_id=task_id)))

    assert excinfo.value.code == "ALREADY_TERMINAL"
    assert fake_celery_control == []
    # No envelope emitted for the rejected attempt.
    assert fake_publisher_emit == []


def test_cancel_failed_task_raises_conflict(fake_celery_control, fake_publisher_emit):
    task = _make_task("FAILED")
    task_id = task.id
    run = _make_run(task_id, "FAILED", celery_task_id=None)

    with pytest.raises(ConflictError):
        asyncio.run(_build_handler(task, run).handle(CancelTaskCommand(task_id=task_id)))

    assert fake_publisher_emit == []


def test_cancel_completed_task_raises_conflict(fake_celery_control, fake_publisher_emit):
    task = _make_task("COMPLETED")
    task_id = task.id
    run = _make_run(task_id, "COMPLETED", celery_task_id=None)

    with pytest.raises(ConflictError):
        asyncio.run(_build_handler(task, run).handle(CancelTaskCommand(task_id=task_id)))

    assert fake_publisher_emit == []


def test_cancel_missing_task_raises_not_found(fake_publisher_emit):
    handler = _build_handler(task=None, run=None)

    with pytest.raises(NotFoundError):
        asyncio.run(
            handler.handle(CancelTaskCommand(task_id=uuid.uuid4(), reason=None))
        )
    assert fake_publisher_emit == []


def test_cancel_succeeds_even_if_revoke_throws(fake_publisher_emit):
    """Revoke failures must NOT roll back the DB state (DB is authoritative)."""
    from app.infrastructure.celery.app import celery_app

    class _BoomControl:
        def revoke(self, task_id: str, **kwargs: Any) -> None:
            raise RuntimeError("broker is down")

    original_control = celery_app.control
    celery_app.control = _BoomControl()
    try:
        task = _make_task("RUNNING")
        task_id = task.id
        run = _make_run(task_id, "RUNNING", celery_task_id="celery-id-x")

        cancelled = asyncio.run(_build_handler(task, run).handle(CancelTaskCommand(task_id=task_id)))

        # DB state still flipped despite revoke failure.
        assert cancelled.status == "CANCELLED"
        assert run.status == "CANCELLED"
        # Helper was still invoked with the failed-revoke flag in payload.
        assert len(fake_publisher_emit) == 1
        assert fake_publisher_emit[0]["envelope"].payload["celery_revoked"] is False
    finally:
        celery_app.control = original_control


def test_cancel_passes_event_store_and_publisher_to_helper(fake_celery_control, fake_publisher_emit):
    """CancelTaskHandler must forward its injected deps to publish_task_event.
    Step 3 owns the helper; this test is the seam contract.
    """
    task = _make_task("RUNNING")
    task_id = task.id
    run = _make_run(task_id, "RUNNING", celery_task_id=None)
    store = _FakeEventStore()
    publisher = _FakePublisher()

    asyncio.run(
        _build_handler(task, run, store=store, publisher=publisher).handle(
            CancelTaskCommand(task_id=task_id)
        )
    )
    assert len(fake_publisher_emit) == 1
    call = fake_publisher_emit[0]
    assert call["store_passed"] is True
    assert call["publisher_passed"] is True


def test_cancel_without_any_run(fake_celery_control, fake_publisher_emit):
    """A task with no TaskRun rows (race / legacy) must still be cancellable."""
    task = _make_task("QUEUED")
    task_id = task.id

    cancelled = asyncio.run(_build_handler(task, run=None).handle(CancelTaskCommand(task_id=task_id)))

    assert cancelled.status == "CANCELLED"
    assert fake_celery_control == []
    # Envelope still emitted with run_id=None.
    assert len(fake_publisher_emit) == 1
    assert fake_publisher_emit[0]["envelope"].run_id is None
