"""Unit-level test for SubmitReviewHandler + RequestReworkHandler via in-memory fakes.

These exercise the application layer's state-machine wiring without touching the
DB or LLM. The fakes implement only the methods the handlers actually call (per
their port Protocols) so tests stay focused.
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.application.commands.request_rework import (
    RequestReworkCommand,
    RequestReworkHandler,
)
from app.application.commands.submit_review import (
    SubmitReviewCommand,
    SubmitReviewHandler,
)
from app.domain.shared.errors import IllegalStateTransition, NotFoundError
from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import ArticleVersion, TaskRun, RUN_TERMINAL_STATUSES


# ----- in-memory fakes (Protocol-conforming subset) -----

class _FakeTaskRepo:
    def __init__(self, task: ArticleTask) -> None:
        self._task = task

    async def add(self, task: ArticleTask) -> None:
        self._task = task

    async def get(self, task_id: uuid.UUID) -> ArticleTask | None:
        return self._task if self._task.id == task_id else None

    async def update(self, task: ArticleTask) -> None:
        self._task = task

    async def list_by_status(self, status: str, limit: int = 50, offset: int = 0) -> list[ArticleTask]:
        return [self._task] if self._task.status == status else []


class _FakeRunRepo:
    def __init__(self, run: TaskRun) -> None:
        self._run = run
        self.created: list[TaskRun] = []

    async def add(self, run: TaskRun) -> None:
        self._run = run

    async def get(self, run_id: uuid.UUID) -> TaskRun | None:
        return self._run

    async def update(self, run: TaskRun) -> None:
        self._run = run

    async def latest_for_task(self, task_id: uuid.UUID) -> TaskRun | None:
        return self._run

    async def list_for_task(self, task_id: uuid.UUID) -> list[TaskRun]:
        return [self._run]


class _FakeVersionRepo:
    def __init__(self, version: ArticleVersion) -> None:
        self._version = version

    async def get(self, version_id: uuid.UUID) -> ArticleVersion | None:
        return self._version

    async def add(self, version: ArticleVersion) -> None:
        self._version = version

    async def update(self, version: ArticleVersion) -> None:
        self._version = version


class _FakeReviewRepo:
    def __init__(self) -> None:
        self.saved: list[Any] = []

    async def add(self, review) -> None:
        self.saved.append(review)


class _FakeLlmRepo:
    """Minimal fake — only `get` is exercised by the rework provider-switch path."""

    def __init__(self, existing: set[uuid.UUID] | None = None) -> None:
        self._existing = existing or set()

    async def get(self, config_id: uuid.UUID):
        # Truthy sentinel = provider exists; None = not found. The handler only
        # checks `if provider is None`, so a bare object suffices.
        return object() if config_id in self._existing else None


class _FakeStyleRepo:
    """Minimal fake — only ``get_version`` is exercised by the diagnose
    baseline resolution (AC-14). Returns the seeded ``StyleVersion`` or
    ``None``; records requested ids so tests can assert lookup order."""

    def __init__(self, versions: dict[uuid.UUID, Any] | None = None) -> None:
        self._versions = versions or {}
        self.requested_ids: list[uuid.UUID] = []

    async def get_version(self, version_id: uuid.UUID):
        self.requested_ids.append(version_id)
        return self._versions.get(version_id)


class _FakeEventStore:
    """Records appended event types (in order) so tests can assert what the
    handler emitted. Returns a persisted-shape envelope so
    ``publish_task_event`` can fan it out without a DB."""

    def __init__(self) -> None:
        self.appended: list[str] = []

    async def append(self, **kwargs: Any):
        from app.adapters.events.envelope import TaskEventEnvelope

        type_ = str(kwargs.get("type_") or "TEST")
        self.appended.append(type_)
        return TaskEventEnvelope(
            event_id=str(uuid.uuid4()),
            task_id=str(kwargs.get("task_id") or uuid.uuid4()),
            run_id=kwargs.get("run_id"),
            type=type_,
            sequence=len(self.appended),
            occurred_at="2099-01-01T00:00:00+00:00",
            payload=dict(kwargs.get("payload") or {}),
        )


@pytest.fixture
def article_task_in_review_state() -> ArticleTask:
    task = ArticleTask(
        topic='墨与纸',
        status='WAITING_REVIEW',
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
    )
    run = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='COMPLETED')
    version = ArticleVersion(
        id=uuid.uuid4(),
        run_id=run.id,
        task_id=task.id,
        version_index=1,
        status='WAITING_REVIEW',
        title='墨与纸',
    )
    return task  # type: ignore[return-value]


def test_submit_review_approves_on_pass_threshold():
    task = ArticleTask(topic='ok', status='WAITING_REVIEW', style_version_id=uuid.uuid4(), llm_provider_config_id=uuid.uuid4())
    run = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='COMPLETED')
    version = ArticleVersion(id=uuid.uuid4(), run_id=run.id, task_id=task.id, version_index=1, status='WAITING_REVIEW')

    fake_task = _FakeTaskRepo(task)
    fake_run = _FakeRunRepo(run)
    fake_version = _FakeVersionRepo(version)
    fake_review = _FakeReviewRepo()
    fake_event = _FakeEventStore()

    handler = SubmitReviewHandler(fake_task, fake_run, fake_version, fake_review, fake_event)
    review, task_status = asyncio.run(
        handler.handle(
            SubmitReviewCommand(
                article_version_id=version.id,
                reviewer_id=uuid.uuid4(),
                score=92,
                comment='tight, evocative',
                rating_detail={'factuality': 90, 'style_match': 95, 'readability': 92},
            )
        )
    )

    assert review.decision == 'APPROVE'
    assert task_status == 'COMPLETED'
    assert version.status == 'COMPLETED'
    assert task.status == 'COMPLETED'
    assert fake_review.saved and fake_review.saved[0].id == review.id
    # Gap B: an approving review emits REVIEW_SUBMITTED then TASK_COMPLETED.
    assert fake_event.appended == ['REVIEW_SUBMITTED', 'TASK_COMPLETED']


def test_submit_review_routes_to_rework_under_threshold():
    task = ArticleTask(topic='ok', status='WAITING_REVIEW', style_version_id=uuid.uuid4(), llm_provider_config_id=uuid.uuid4())
    run = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='COMPLETED')
    version = ArticleVersion(id=uuid.uuid4(), run_id=run.id, task_id=task.id, version_index=1, status='WAITING_REVIEW')

    fake_task = _FakeTaskRepo(task)
    fake_run = _FakeRunRepo(run)
    fake_version = _FakeVersionRepo(version)
    fake_review = _FakeReviewRepo()
    fake_event = _FakeEventStore()

    handler = SubmitReviewHandler(fake_task, fake_run, fake_version, fake_review, fake_event)
    review, task_status = asyncio.run(
        handler.handle(
            SubmitReviewCommand(
                article_version_id=version.id,
                reviewer_id=uuid.uuid4(),
                score=70,
                comment='narrative drift',
                rating_detail={'factuality': 70, 'style_match': 60, 'readability': 80},
            )
        )
    )

    assert review.decision == 'REQUEST_REWORK'
    # SubmitReview does NOT change task status — the caller must call RequestRework.
    assert task_status == 'WAITING_REVIEW'
    # Gap B: a rework review emits only REVIEW_SUBMITTED (no TASK_COMPLETED);
    # the explicit RequestRework command emits TASK_REWORK_REQUESTED.
    assert fake_event.appended == ['REVIEW_SUBMITTED']


def test_request_rework_creates_a_new_run_via_reenter_queue(monkeypatch):
    task = ArticleTask(topic='ok', status='WAITING_REVIEW', style_version_id=uuid.uuid4(), llm_provider_config_id=uuid.uuid4())
    run = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='COMPLETED')
    version = ArticleVersion(id=uuid.uuid4(), run_id=run.id, task_id=task.id, version_index=1, status='WAITING_REVIEW')

    # Patch send_task so the test never hits a real broker, and so we
    # can assert the rework run was actually enqueued. This is the
    # regression guard for the "stuck in QUEUED after rework" bug —
    # RequestReworkHandler used to create the run but never kick Celery.
    sent: list = []
    from app.infrastructure.celery.app import celery_app

    def _send(name, args=None, **kwargs):  # noqa: ARG005
        sent.append((name, args))
        return SimpleNamespace(id="celery-fake-rework")

    monkeypatch.setattr(celery_app, "send_task", _send)

    fake_task = _FakeTaskRepo(task)
    fake_run = _FakeRunRepo(run)
    fake_version = _FakeVersionRepo(version)
    fake_event = _FakeEventStore()

    handler = RequestReworkHandler(fake_task, fake_run, fake_version, fake_event)
    new_run = asyncio.run(
        handler.handle(
            RequestReworkCommand(
                article_version_id=version.id,
                requested_reflection_rounds=2,
                rework_suggestion='tighten the second half',
            )
        )
    )

    assert new_run.run_index == 2
    assert new_run.task_id == task.id
    # Task moved to REWORKING → QUEUED per the state machine.
    assert task.status == 'QUEUED'
    # Gap B: rework emits TASK_REWORK_REQUESTED.
    assert fake_event.appended == ['TASK_REWORK_REQUESTED']
    # The rework run MUST be enqueued to the worker (the bug was: it wasn't).
    assert sent, "rework did not enqueue a Celery task — run would stay QUEUED forever"
    assert sent[0][0] == "app.worker.tasks.run_task.run_task_run"
    assert sent[0][1] == [str(task.id), str(new_run.id)]
    assert new_run.celery_task_id == "celery-fake-rework"


def test_request_rework_switches_provider(monkeypatch):
    """Re-work with llm_provider_config_id rewrites the task's provider, so the
    worker's _resolve_provider picks it up for the new run. Mirrors the existing
    max_reflection_rounds rewrite (no per-run override, no schema change)."""
    original = uuid.uuid4()
    switched = uuid.uuid4()
    task = ArticleTask(
        topic='ok', status='WAITING_REVIEW', style_version_id=uuid.uuid4(), llm_provider_config_id=original
    )
    run = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='COMPLETED')
    version = ArticleVersion(
        id=uuid.uuid4(), run_id=run.id, task_id=task.id, version_index=1, status='WAITING_REVIEW'
    )

    from app.infrastructure.celery.app import celery_app

    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: SimpleNamespace(id="celery-fake"))

    handler = RequestReworkHandler(
        _FakeTaskRepo(task),
        _FakeRunRepo(run),
        _FakeVersionRepo(version),
        _FakeEventStore(),
        llm_repo=_FakeLlmRepo({switched}),
    )
    asyncio.run(
        handler.handle(
            RequestReworkCommand(
                article_version_id=version.id,
                requested_reflection_rounds=3,
                rework_suggestion='tighten the second half',
                llm_provider_config_id=switched,
            )
        )
    )

    assert task.llm_provider_config_id == switched
    assert task.max_reflection_rounds == 3


def test_request_rework_unknown_provider_raises_not_found(monkeypatch):
    """Switching to a non-existent provider config must raise NotFoundError and
    leave the task's provider untouched (fail closed — never a silent fallback)."""
    original = uuid.uuid4()
    task = ArticleTask(
        topic='ok', status='WAITING_REVIEW', style_version_id=uuid.uuid4(), llm_provider_config_id=original
    )
    run = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='COMPLETED')
    version = ArticleVersion(
        id=uuid.uuid4(), run_id=run.id, task_id=task.id, version_index=1, status='WAITING_REVIEW'
    )

    from app.infrastructure.celery.app import celery_app

    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: SimpleNamespace(id="celery-fake"))

    handler = RequestReworkHandler(
        _FakeTaskRepo(task),
        _FakeRunRepo(run),
        _FakeVersionRepo(version),
        _FakeEventStore(),
        llm_repo=_FakeLlmRepo(set()),  # provider does not exist
    )
    with pytest.raises(NotFoundError):
        asyncio.run(
            handler.handle(
                RequestReworkCommand(
                    article_version_id=version.id,
                    requested_reflection_rounds=2,
                    rework_suggestion='tighten the second half',
                    llm_provider_config_id=uuid.uuid4(),
                )
            )
        )
    assert task.llm_provider_config_id == original


# =====================================================================
# AC-14 — diagnose baseline style version pre-flight (RequestReworkHandler)
# =====================================================================


def _rework_handler_scaffold(style_versions, *, style_repo=None):
    """Shared scaffold: WAITING_REVIEW task + completed run + version, wired
    to a handler with a ``_FakeStyleRepo`` seeded with ``style_versions``.
    Returns (handler, task, version). ``celery_app.send_task`` is patched by
    the caller."""
    from app.domain.style.style import StyleVersion

    style_id = uuid.uuid4()
    versions: dict[uuid.UUID, StyleVersion] = {}
    for vid, desc in style_versions.items():
        v = StyleVersion(id=vid, writing_style_id=style_id, description=desc)
        versions[vid] = v
    pinned = next(iter(style_versions))  # first seeded = the task pin
    task = ArticleTask(
        topic='ok',
        status='WAITING_REVIEW',
        style_version_id=pinned,
        llm_provider_config_id=uuid.uuid4(),
    )
    run = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='COMPLETED')
    version = ArticleVersion(
        id=uuid.uuid4(), run_id=run.id, task_id=task.id, version_index=1, status='WAITING_REVIEW'
    )
    repo = style_repo or _FakeStyleRepo(versions)
    handler = RequestReworkHandler(
        _FakeTaskRepo(task),
        _FakeRunRepo(run),
        _FakeVersionRepo(version),
        _FakeEventStore(),
        style_repo=repo,
    )
    return handler, task, version, repo


def test_request_rework_diagnose_baseline_override_forwarded_as_args5(monkeypatch):
    """AC-14 — diagnose_style with an explicit same-style baseline version
    passes that version id as the trailing Celery arg (args[5]), and the
    pre-flight ``get_version`` runs BEFORE the rework commits."""
    v1, v2 = uuid.uuid4(), uuid.uuid4()
    handler, task, version, repo = _rework_handler_scaffold({v1: 'old', v2: 'new'})

    sent: list = []
    from app.infrastructure.celery.app import celery_app
    monkeypatch.setattr(celery_app, "send_task", lambda name, args=None, **k: sent.append((name, args)) or SimpleNamespace(id="celery-fake"))

    asyncio.run(
        handler.handle(
            RequestReworkCommand(
                article_version_id=version.id,
                requested_reflection_rounds=2,
                rework_suggestion='tighten',
                diagnose_style=True,
                diagnose_style_version_id=v2,
            )
        )
    )

    diag = [s for s in sent if s[0] == "app.worker.tasks.diagnose_style.diagnose_style_run"]
    assert diag, "diagnose_style fan-out not enqueued"
    args = diag[0][1]
    assert len(args) == 6
    import json as _json
    assert _json.loads(args[5]) == str(v2)
    # Pre-flight resolved the override version before the rework committed:
    # the override id is the one looked up (the helper also loads the pin
    # first to establish the style, so v1 appears then v2).
    assert v2 in repo.requested_ids


def test_request_rework_diagnose_baseline_omitted_defaults_to_task_pin(monkeypatch):
    """AC-14 — diagnose_style WITHOUT an explicit baseline omits args[5]'s
    value as null → worker falls back to the task pin (today's behaviour)."""
    v1 = uuid.uuid4()
    handler, task, version, repo = _rework_handler_scaffold({v1: 'only'})

    sent: list = []
    from app.infrastructure.celery.app import celery_app
    monkeypatch.setattr(celery_app, "send_task", lambda name, args=None, **k: sent.append((name, args)) or SimpleNamespace(id="celery-fake"))

    asyncio.run(
        handler.handle(
            RequestReworkCommand(
                article_version_id=version.id,
                requested_reflection_rounds=2,
                rework_suggestion='tighten',
                diagnose_style=True,
                # diagnose_style_version_id intentionally omitted
            )
        )
    )

    diag = [s for s in sent if s[0] == "app.worker.tasks.diagnose_style.diagnose_style_run"]
    import json as _json
    # Omitted baseline → handler resolves the task pin itself and forwards
    # it explicitly as args[5] (the worker re-validates either way). The
    # trailing-arg "null" default only applies to OLD in-flight 5-arg
    # Celery messages that predate this column.
    assert _json.loads(diag[0][1][5]) == str(v1)


def test_request_rework_diagnose_baseline_cross_style_raises_422(monkeypatch):
    """AC-14 — a baseline version belonging to a DIFFERENT style is rejected
    with ValidationError BEFORE the rework commits; nothing is enqueued."""
    from app.domain.shared.errors import ValidationError
    from app.domain.style.style import StyleVersion

    v1 = uuid.uuid4()
    other_style = uuid.uuid4()
    foreign = StyleVersion(id=uuid.uuid4(), writing_style_id=other_style, description='foreign style')
    # Seed only the pin in the style repo; the foreign version lives in a
    # separate entry so the repo returns it for its own id but its style ≠ task style.
    handler, task, version, repo = _rework_handler_scaffold({v1: 'pin'})
    repo._versions[foreign.id] = foreign  # reachable but cross-style

    sent: list = []
    from app.infrastructure.celery.app import celery_app
    monkeypatch.setattr(celery_app, "send_task", lambda name, args=None, **k: sent.append((name, args)) or SimpleNamespace(id="celery-fake"))

    with pytest.raises(ValidationError):
        asyncio.run(
            handler.handle(
                RequestReworkCommand(
                    article_version_id=version.id,
                    requested_reflection_rounds=2,
                    rework_suggestion='tighten',
                    diagnose_style=True,
                    diagnose_style_version_id=foreign.id,
                )
            )
        )
    # No rework run, no diagnose fan-out — fail closed.
    assert sent == []


def test_request_rework_diagnose_baseline_missing_raises_not_found(monkeypatch):
    """AC-14 — a baseline version id that does not exist raises NotFoundError
    before the rework commits (delete race surfaced cleanly at request time)."""
    v1 = uuid.uuid4()
    handler, task, version, repo = _rework_handler_scaffold({v1: 'pin'})

    sent: list = []
    from app.infrastructure.celery.app import celery_app
    monkeypatch.setattr(celery_app, "send_task", lambda name, args=None, **k: sent.append((name, args)) or SimpleNamespace(id="celery-fake"))

    with pytest.raises(NotFoundError):
        asyncio.run(
            handler.handle(
                RequestReworkCommand(
                    article_version_id=version.id,
                    requested_reflection_rounds=2,
                    rework_suggestion='tighten',
                    diagnose_style=True,
                    diagnose_style_version_id=uuid.uuid4(),  # not seeded
                )
            )
        )
    assert sent == []


def test_submit_review_on_nonexistent_version_raises_not_found():
    fake_task = _FakeTaskRepo(ArticleTask(topic='ok', style_version_id=uuid.uuid4(), llm_provider_config_id=uuid.uuid4()))
    fake_run = _FakeRunRepo(TaskRun(id=uuid.uuid4(), task_id=uuid.uuid4(), run_index=1, status='COMPLETED'))
    fake_version = _FakeVersionRepo(ArticleVersion(id=uuid.uuid4(), run_id=uuid.uuid4(), task_id=uuid.uuid4(), version_index=1, status='DRAFT'))
    fake_review = _FakeReviewRepo()
    fake_event = _FakeEventStore()

    handler = SubmitReviewHandler(fake_task, fake_run, fake_version, fake_review, fake_event)
    with pytest.raises(NotFoundError):
        asyncio.run(
            handler.handle(
                SubmitReviewCommand(
                    article_version_id=uuid.uuid4(),
                    reviewer_id=uuid.uuid4(),
                    score=85,
                    comment='x',
                    rating_detail={},
                )
            )
        )


def test_submit_review_rejects_when_task_not_in_review_state():
    task = ArticleTask(topic='ok', status='RUNNING', style_version_id=uuid.uuid4(), llm_provider_config_id=uuid.uuid4())
    version = ArticleVersion(id=uuid.uuid4(), run_id=uuid.uuid4(), task_id=task.id, version_index=1, status='DRAFT')

    fake_task = _FakeTaskRepo(task)
    fake_run = _FakeRunRepo(TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='RUNNING'))
    fake_version = _FakeVersionRepo(version)
    fake_review = _FakeReviewRepo()
    fake_event = _FakeEventStore()

    handler = SubmitReviewHandler(fake_task, fake_run, fake_version, fake_review, fake_event)
    with pytest.raises(IllegalStateTransition):
        asyncio.run(
            handler.handle(
                SubmitReviewCommand(
                    article_version_id=version.id,
                    reviewer_id=uuid.uuid4(),
                    score=85,
                    comment='x',
                    rating_detail={},
                )
            )
        )


def test_submit_review_approve_terminalizes_a_running_run():
    """APPROVE on a RUNNING run must flip it to COMPLETED + stamp
    finished_at. This is the fix for the "运行历史 v1 永远生成中"
    bug — the run-history panel reads raw ``TaskRun.status`` and
    would otherwise stay ``RUNNING`` until a worker ever called
    ``run.complete()`` (which only the approve path can do)."""
    import datetime as _dt

    task = ArticleTask(
        topic='ok',
        status='WAITING_REVIEW',
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
    )
    run = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='RUNNING')
    version = ArticleVersion(
        id=uuid.uuid4(),
        run_id=run.id,
        task_id=task.id,
        version_index=1,
        status='WAITING_REVIEW',
    )

    fake_task = _FakeTaskRepo(task)
    fake_run = _FakeRunRepo(run)
    fake_version = _FakeVersionRepo(version)
    fake_review = _FakeReviewRepo()
    fake_event = _FakeEventStore()

    handler = SubmitReviewHandler(fake_task, fake_run, fake_version, fake_review, fake_event)
    review, task_status = asyncio.run(
        handler.handle(
            SubmitReviewCommand(
                article_version_id=version.id,
                reviewer_id=uuid.uuid4(),
                score=92,
                comment='tight, evocative',
                rating_detail={'factuality': 90, 'style_match': 95, 'readability': 92},
            )
        )
    )

    assert review.decision == 'APPROVE'
    assert task_status == 'COMPLETED'
    # The previously RUNNING run is now terminalized.
    assert run.status == 'COMPLETED'
    assert run.finished_at is not None
    assert isinstance(run.finished_at, _dt.datetime)


def test_submit_review_request_rework_leaves_run_non_terminal():
    """REQUEST_REWORK must NOT mutate the run. Lifecycle terminalization
    is the responsibility of RequestReworkHandler (the explicit
    re-launch entry-point); SubmitReview on a rework decision only
    persists the review."""
    task = ArticleTask(
        topic='ok',
        status='WAITING_REVIEW',
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
    )
    run = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='RUNNING')
    version = ArticleVersion(
        id=uuid.uuid4(),
        run_id=run.id,
        task_id=task.id,
        version_index=1,
        status='WAITING_REVIEW',
    )

    fake_task = _FakeTaskRepo(task)
    fake_run = _FakeRunRepo(run)
    fake_version = _FakeVersionRepo(version)
    fake_review = _FakeReviewRepo()
    fake_event = _FakeEventStore()

    handler = SubmitReviewHandler(fake_task, fake_run, fake_version, fake_review, fake_event)
    review, task_status = asyncio.run(
        handler.handle(
            SubmitReviewCommand(
                article_version_id=version.id,
                reviewer_id=uuid.uuid4(),
                score=70,
                comment='needs more depth',
                rating_detail={'factuality': 70, 'style_match': 60, 'readability': 80},
            )
        )
    )

    assert review.decision == 'REQUEST_REWORK'
    assert task_status == 'WAITING_REVIEW'
    # Run stays RUNNING; RequestReworkHandler will terminalize it.
    assert run.status == 'RUNNING'
    assert run.finished_at is None


def test_submit_review_approve_is_idempotent_when_run_already_terminal():
    """APPROVE on a run that is already in RUN_TERMINAL_STATUSES must
    not re-stamp ``finished_at`` or raise. Mirrors cancel_task's
    idempotency guard: legacy data, retry-after-cancel, or an
    operator-patched row must not blow up the request."""
    import datetime as _dt

    task = ArticleTask(
        topic='ok',
        status='WAITING_REVIEW',
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
    )
    pre_stamped = _dt.datetime(2099, 1, 1, tzinfo=_dt.timezone.utc)
    run = TaskRun(
        id=uuid.uuid4(),
        task_id=task.id,
        run_index=1,
        status='COMPLETED',
        finished_at=pre_stamped,
    )
    version = ArticleVersion(
        id=uuid.uuid4(),
        run_id=run.id,
        task_id=task.id,
        version_index=1,
        status='WAITING_REVIEW',
    )

    fake_task = _FakeTaskRepo(task)
    fake_run = _FakeRunRepo(run)
    fake_version = _FakeVersionRepo(version)
    fake_review = _FakeReviewRepo()
    fake_event = _FakeEventStore()

    handler = SubmitReviewHandler(fake_task, fake_run, fake_version, fake_review, fake_event)
    review, task_status = asyncio.run(
        handler.handle(
            SubmitReviewCommand(
                article_version_id=version.id,
                reviewer_id=uuid.uuid4(),
                score=92,
                comment='',
                rating_detail={},
            )
        )
    )

    assert review.decision == 'APPROVE'
    assert task_status == 'COMPLETED'
    # Already-terminal run is left alone — ``finished_at`` preserved.
    assert run.status == 'COMPLETED'
    assert run.finished_at == pre_stamped
    assert run.status in RUN_TERMINAL_STATUSES


def test_request_rework_terminalizes_previous_run(monkeypatch):
    """RequestReworkHandler must terminalize the outgoing RUNNING run
    before queuing the new one. Otherwise every rework leaks a
    "永远生成中" sibling — same class of bug as the approve path."""
    import datetime as _dt

    # Avoid hitting a real broker (handle now enqueues the worker).
    from app.infrastructure.celery.app import celery_app
    monkeypatch.setattr(celery_app, "send_task", lambda *a, **k: SimpleNamespace(id="x"))

    task = ArticleTask(
        topic='ok',
        status='WAITING_REVIEW',
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
    )
    previous = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=1, status='RUNNING')
    version = ArticleVersion(
        id=uuid.uuid4(),
        run_id=previous.id,
        task_id=task.id,
        version_index=1,
        status='WAITING_REVIEW',
    )

    fake_task = _FakeTaskRepo(task)
    fake_run = _FakeRunRepo(previous)
    fake_version = _FakeVersionRepo(version)
    fake_event = _FakeEventStore()

    handler = RequestReworkHandler(fake_task, fake_run, fake_version, fake_event)
    new_run = asyncio.run(
        handler.handle(
            RequestReworkCommand(
                article_version_id=version.id,
                requested_reflection_rounds=2,
                rework_suggestion='tighten the second half',
            )
        )
    )

    assert new_run.run_index == 2
    assert new_run.status == 'QUEUED'
    # Previous run terminalized in the same transaction.
    assert previous.status == 'COMPLETED'
    assert previous.finished_at is not None
    assert isinstance(previous.finished_at, _dt.datetime)
    assert previous.status in RUN_TERMINAL_STATUSES


class _FakeVersionRepoLatest:
    """Version-repo fake for GetTaskDetailHandler tests: returns a fixed
    task-wide latest version. Mirrors how the real repo's
    ``latest_for_task`` picks the highest version_index across all runs
    (independent of which run is newest) — unlike ``latest_for_run``, which
    scopes to one run and returns None when that run has no version yet.
    """

    def __init__(self, latest: ArticleVersion | None) -> None:
        self._latest = latest

    async def latest_for_task(self, task_id: uuid.UUID) -> ArticleVersion | None:
        return self._latest


def test_get_task_detail_returns_task_wide_latest_version_when_newest_run_has_none():
    """Regression: ``latest_version`` must be the task-wide highest
    version_index, NOT scoped to the latest run.

    A rework creates a new run (run_index+1) before its draft produces a
    version, so during the rework window the newest run has NO version.
    Scoping latest_version to the latest run returned None mid-rework, and
    the detail page's "最新正文" card blanked out instead of continuing to
    show the previous version's body. ``version_index`` is task-wide
    monotonic, so the previous run's version (which still has content) must
    surface.
    """
    from app.application.queries.task_queries import (
        GetTaskDetailHandler,
        GetTaskDetailQuery,
    )

    task = ArticleTask(
        topic="ok",
        status="REWORKING",
        style_version_id=uuid.uuid4(),
        llm_provider_config_id=uuid.uuid4(),
    )
    # Newest run (the rework) exists but has produced no version yet.
    run2 = TaskRun(id=uuid.uuid4(), task_id=task.id, run_index=2, status="RUNNING")
    # Previous run's version — the body the detail page should keep showing.
    prev_version = ArticleVersion(
        id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        task_id=task.id,
        version_index=1,
        status="WAITING_REVIEW",
    )

    handler = GetTaskDetailHandler(
        _FakeTaskRepo(task),
        _FakeRunRepo(run2),  # latest_for_task → run2 (newest)
        _FakeVersionRepoLatest(prev_version),  # latest_for_task → prev_version
    )
    result_task, result_run, result_version = asyncio.run(
        handler.handle(GetTaskDetailQuery(task_id=task.id))
    )

    assert result_run is not None and result_run.id == run2.id
    assert result_version is not None, (
        "latest_version was None during the rework window — the 最新正文 "
        "card would blank out instead of showing the previous version's body"
    )
    assert result_version.id == prev_version.id
