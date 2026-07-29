"""Unit tests for RetryTaskHandler (US4 follow-up / FR-012-adjacent).

Each test wires in-memory fakes for the task / run repos, the event
store, and the publisher. The Celery ``send_task`` is patched on the
imported ``celery_app`` so we never need a real broker. Mirrors the
shape of ``test_cancel_task.py`` — the same Fakes, the same publish
seam-trick via ``sys.modules``, the same cancel-fake-control fixture —
so cancel and retry stay structurally comparable.
"""
from __future__ import annotations

import asyncio
import sys
import types
import uuid
from typing import Any

import pytest

from app.adapters.events.envelope import TaskEventEnvelope
from app.application.commands.retry_task import (
    RetryTaskCommand,
    RetryTaskHandler,
)
from app.domain.shared.errors import ConflictError, NotFoundError
from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import TaskRun


# ------------------------------------------------------------------
# in-memory fakes (kept identical to test_cancel_task.py so the two
# test files read as siblings — the parallel structure is intentional)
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


class _FakeRunRepo:
    def __init__(self, runs: list[TaskRun] | None = None) -> None:
        # Tracks every run for a task — needed because retry appends a
        # brand-new run and ``latest_for_task`` must respect ordering.
        self._runs = list(runs or [])

    async def add(self, run: TaskRun) -> None:
        self._runs.append(run)

    async def get(self, run_id: uuid.UUID) -> TaskRun | None:
        for r in self._runs:
            if r.id == run_id:
                return r
        return None

    async def latest_for_task(self, task_id: uuid.UUID) -> TaskRun | None:
        mine = [r for r in self._runs if r.task_id == task_id]
        return max(mine, key=lambda r: r.run_index) if mine else None

    async def list_for_task(self, task_id: uuid.UUID) -> list[TaskRun]:
        return [r for r in self._runs if r.task_id == task_id]

    async def update(self, run: TaskRun) -> None:
        for i, r in enumerate(self._runs):
            if r.id == run.id:
                self._runs[i] = run
                return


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

def _make_task(status: str) -> ArticleTask:
    """Build an ArticleTask in the given dead-end state.

    The state machine forbids DRAFT → COMPLETED/FAILED via transition_to,
    so we route through the live transitions where possible (CANCELLED)
    and slide the status attribute for terminal-only states (FAILED /
    COMPLETED). Same trick ``test_cancel_task.py`` uses; the production
    code path that gets us into FAILED goes through run_reflection_graph,
    which the test isn't trying to exercise.
    """
    t = ArticleTask(
        topic="Retry me",
        max_reflection_rounds=2,
        web_search_enabled=False,
        use_knowledge_base=True,
        selected_material_ids=[],
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
    )
    if status == "CANCELLED":
        t.submit_to_queue()
        t.cancel()
    elif status in ("FAILED", "COMPLETED"):
        # go through RUNNING so the state machine is happy, then slide
        t.submit_to_queue()
        t.start()
        t.status = status
    else:
        raise ValueError(f"unsupported helper status {status!r}")
    return t


def _make_run(task_id: uuid.UUID, index: int, status: str) -> TaskRun:
    r = TaskRun(task_id=task_id, run_index=index, status="QUEUED")
    if status == "FAILED":
        r.start()
        r.fail(code="E", message="x")
    elif status == "CANCELLED":
        r.cancel()
    elif status == "COMPLETED":
        r.start()
        r.complete()
    return r


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------

@pytest.fixture
def fake_celery_send(monkeypatch):
    """Replace ``celery_app.send_task`` with a recording fake.

    The route layer doesn't depend on this fixture directly, but the
    RetryTaskHandler does — we want every test to capture the broker
    call so we can assert (or, for the failure-path test, replace it
    with a raising callable).
    """
    from app.infrastructure.celery.app import celery_app

    calls: list[dict[str, Any]] = []

    def _send(*args: Any, **kwargs: Any):
        calls.append({"args": args, "kwargs": kwargs})
        return types.SimpleNamespace(id=f"celery-fake-{uuid.uuid4().hex}")

    monkeypatch.setattr(celery_app, "send_task", _send)
    return calls


@pytest.fixture
def fake_publisher_emit(monkeypatch):
    """Install a fake ``publish_task_event`` module to capture envelopes.

    Same trick as ``test_cancel_task.py`` — the handler imports the helper
    by module name; replacing the module entry in ``sys.modules`` is the
    cleanest seam. Returning a list lets each test assert on emissions.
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
        object.__setattr__(envelope, "sequence", 1)
        return envelope

    fake_mod = types.ModuleType("app.infrastructure.events.publish")
    fake_mod.publish_task_event = _publish  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "app.infrastructure.events.publish", fake_mod)
    return captured


# ------------------------------------------------------------------
# Tests
# ------------------------------------------------------------------

def _build_handler(task, run_repo, store=None, publisher=None):
    return RetryTaskHandler(
        _FakeTaskRepo(task), run_repo, store or _FakeEventStore(), publisher=publisher
    )


def test_retry_failed_task_creates_new_run_and_emits_event(
    fake_celery_send, fake_publisher_emit
):
    task = _make_task("FAILED")
    task_id = task.id
    previous_run = _make_run(task_id, 1, "FAILED")
    run_repo = _FakeRunRepo([previous_run])

    new_run, new_run_id = asyncio.run(
        _build_handler(task, run_repo).handle(RetryTaskCommand(task_id=task_id))
    )

    # Task flipped back to QUEUED; new run sits at index 2 with QUEUED.
    assert task.status == "QUEUED"
    assert new_run.run_index == 2
    assert new_run.status == "QUEUED"
    assert new_run.id == new_run_id
    # Celery got exactly one kick with the new run id.
    assert len(fake_celery_send) == 1
    sent = fake_celery_send[0]
    # Celery's send_task(name, args=None, kwargs=None, …) — the worker
    # task name is the first positional and the task/run ids land in
    # kwargs["args"]. Both branches are captured.
    assert sent["args"][0] == "app.worker.tasks.run_task.run_task_run"
    assert sent["kwargs"]["args"] == [str(task_id), str(new_run.id)]
    # Celery id was persisted back onto the run via run_repo.update.
    assert new_run.celery_task_id is not None
    # TASK_RETRIED envelope fired with previous + new run ids.
    assert len(fake_publisher_emit) == 1
    env = fake_publisher_emit[0]["envelope"]
    assert env.type == "TASK_RETRIED"
    assert env.payload["previous_run_id"] == str(previous_run.id)
    assert env.payload["new_run_id"] == str(new_run.id)
    assert env.payload["new_run_index"] == 2
    assert env.payload["task_status"] == "QUEUED"


def test_retry_cancelled_task_is_allowed(fake_celery_send, fake_publisher_emit):
    task = _make_task("CANCELLED")
    task_id = task.id
    previous_run = _make_run(task_id, 1, "CANCELLED")
    run_repo = _FakeRunRepo([previous_run])

    new_run, _ = asyncio.run(
        _build_handler(task, run_repo).handle(RetryTaskCommand(task_id=task_id))
    )

    assert task.status == "QUEUED"
    assert new_run.run_index == 2
    assert new_run.status == "QUEUED"
    assert len(fake_celery_send) == 1


def test_retry_running_task_raises_conflict(fake_celery_send, fake_publisher_emit):
    """A task mid-flight is not retryable — the user should cancel first."""
    t = ArticleTask(
        topic="running",
        max_reflection_rounds=2,
        web_search_enabled=False,
        use_knowledge_base=True,
        selected_material_ids=[],
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
        created_by=uuid.uuid4(),
    )
    t.submit_to_queue()
    t.start()
    assert t.status == "RUNNING"

    run_repo = _FakeRunRepo([_make_run(t.id, 1, "RUNNING")])
    handler = _build_handler(t, run_repo)

    with pytest.raises(ConflictError) as excinfo:
        asyncio.run(handler.handle(RetryTaskCommand(task_id=t.id)))

    assert excinfo.value.code == "NOT_RETRYABLE"
    assert excinfo.value.details["status"] == "RUNNING"
    # No celery kick and no event for the rejected attempt.
    assert fake_celery_send == []
    assert fake_publisher_emit == []


def test_retry_completed_task_raises_conflict(fake_celery_send, fake_publisher_emit):
    """COMPLETED is intentionally excluded — finished tasks already produced
    the artefact the user wanted; the right next step is CreateTask."""
    task = _make_task("COMPLETED")
    task_id = task.id
    run_repo = _FakeRunRepo([_make_run(task_id, 1, "COMPLETED")])

    with pytest.raises(ConflictError) as excinfo:
        asyncio.run(
            _build_handler(task, run_repo).handle(RetryTaskCommand(task_id=task_id))
        )

    assert excinfo.value.code == "NOT_RETRYABLE"
    assert excinfo.value.details["status"] == "COMPLETED"
    assert fake_celery_send == []
    assert fake_publisher_emit == []


def test_retry_missing_task_raises_not_found(fake_celery_send, fake_publisher_emit):
    handler = _build_handler(task=None, run_repo=_FakeRunRepo())

    with pytest.raises(NotFoundError):
        asyncio.run(handler.handle(RetryTaskCommand(task_id=uuid.uuid4())))

    assert fake_celery_send == []
    assert fake_publisher_emit == []


def test_retry_without_any_previous_run_starts_at_index_one(
    fake_celery_send, fake_publisher_emit
):
    """Edge case: a task that has zero TaskRun rows still gets a clean
    retry with run_index=1. Happens when a FAILED task failed before its
    first run was even enqueued (e.g. style validation rollback)."""
    task = _make_task("FAILED")
    task_id = task.id
    run_repo = _FakeRunRepo(runs=[])

    new_run, _ = asyncio.run(
        _build_handler(task, run_repo).handle(RetryTaskCommand(task_id=task_id))
    )

    assert new_run.run_index == 1
    assert fake_publisher_emit[0]["envelope"].payload["previous_run_id"] is None


def test_retry_succeeds_even_if_celery_send_fails(monkeypatch, fake_publisher_emit):
    """Broker outage must NOT roll back the DB state — same policy as cancel.
    The run is queued in DB; an operator can re-kick the worker."""
    from app.infrastructure.celery.app import celery_app

    def _boom(*args, **kwargs):
        raise RuntimeError("broker is down")

    monkeypatch.setattr(celery_app, "send_task", _boom)

    task = _make_task("FAILED")
    task_id = task.id
    previous_run = _make_run(task_id, 1, "FAILED")
    run_repo = _FakeRunRepo([previous_run])

    new_run, _ = asyncio.run(
        _build_handler(task, run_repo).handle(RetryTaskCommand(task_id=task_id))
    )

    # DB state still flipped despite the broker failure.
    assert task.status == "QUEUED"
    assert new_run.run_index == 2
    assert new_run.status == "QUEUED"
    assert new_run.celery_task_id is None  # never got a celery id
    # Event was still emitted — the run exists, the retry happened.
    assert len(fake_publisher_emit) == 1


def test_retry_preserves_task_params(fake_celery_send, fake_publisher_emit):
    """Re-running is deliberately a no-op on params. Topic, max rounds,
    style/LLM ids, materials — all must survive the retry untouched."""
    material_id = uuid.uuid4()
    style_version_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    creator_id = uuid.uuid4()

    t = ArticleTask(
        topic="原 topic 保留",
        max_reflection_rounds=4,
        web_search_enabled=True,
        use_knowledge_base=False,
        selected_material_ids=[material_id],
        style_version_id=style_version_id,
        llm_provider_config_id=provider_id,
        created_by=creator_id,
        status="FAILED",
    )
    # mark it failed via the same slide-the-status trick used elsewhere.
    t.submit_to_queue()
    t.start()
    t.status = "FAILED"

    run_repo = _FakeRunRepo([_make_run(t.id, 1, "FAILED")])

    asyncio.run(_build_handler(t, run_repo).handle(RetryTaskCommand(task_id=t.id)))

    assert t.topic == "原 topic 保留"
    assert t.max_reflection_rounds == 4
    assert t.web_search_enabled is True
    assert t.use_knowledge_base is False
    assert t.selected_material_ids == [material_id]
    assert t.style_version_id == style_version_id
    assert t.llm_provider_config_id == provider_id
    assert t.created_by == creator_id


def test_retry_increments_run_index_even_after_multiple_failures(
    fake_celery_send, fake_publisher_emit
):
    """Three back-to-back retries on the same task must produce run_index
    2, 3, 4 — i.e. retry increments monotonically, never resets."""
    task = _make_task("FAILED")
    task_id = task.id
    # Seed with two prior failed runs (indices 1 and 2).
    run_repo = _FakeRunRepo([
        _make_run(task_id, 1, "FAILED"),
        _make_run(task_id, 2, "FAILED"),
    ])

    new_run, _ = asyncio.run(
        _build_handler(task, run_repo).handle(RetryTaskCommand(task_id=task_id))
    )

    assert new_run.run_index == 3
    runs = _list_runs_sync(run_repo, task_id)
    assert len(runs) == 3


def _list_runs_sync(run_repo, task_id):
    """Call the async list_for_task without ceremony. asyncio.run in a
    test helper keeps the assertion line readable."""
    import asyncio as _asyncio
    return _asyncio.run(run_repo.list_for_task(task_id))