"""Unit tests for ``CreateTaskHandler`` style-version resolution (B3 regression).

**The 2026-07-29 reversal move.** The wire-format ``cmd.style_id`` is the
style GROUP id (the frontend passes the same id it always did). The
handler resolves it to the style's ``current_version_id`` and pins that
version on the task (``article_tasks.style_version_id``).

If the style has no current version (transient post-migration state),
the handler raises ``ConflictError`` (409) — every article task MUST
carry a concrete version snapshot so the drafter's system message has
a single source of truth. Regression coverage for the B3 bug class.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import is_dataclass
from typing import Any

import pytest

from app.application.commands.create_task import (
    CreateTaskCommand,
    CreateTaskHandler,
)
from app.domain.shared.errors import ConflictError, NotFoundError
from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import TaskRun
from app.domain.style.style import StyleVersion, WritingStyle


# ----- in-memory fakes (Protocol-conforming subset) -----

class _FakeTaskRepo:
    def __init__(self) -> None:
        self._tasks: dict[uuid.UUID, ArticleTask] = {}

    async def add(self, task: ArticleTask) -> None:
        self._tasks[task.id] = task


class _FakeRunRepo:
    def __init__(self) -> None:
        self._runs: list[TaskRun] = []

    async def add(self, run: TaskRun) -> None:
        self._runs.append(run)


class _FakeStyleRepo:
    def __init__(self) -> None:
        self._styles: dict[uuid.UUID, WritingStyle] = {}
        self._versions: dict[uuid.UUID, StyleVersion] = {}

    async def get_style(self, style_id) -> WritingStyle | None:
        return self._styles.get(style_id)

    async def get_current_version(self, style_id) -> StyleVersion | None:
        style = self._styles.get(style_id)
        if style is None or style.current_version_id is None:
            return None
        return self._versions.get(style.current_version_id)


class _FakeLlmRepo:
    def __init__(self) -> None:
        self._providers: dict[uuid.UUID, Any] = {}

    async def get(self, provider_id):
        return self._providers.get(provider_id)


def _seed_style_with_current_version(
    style_repo: _FakeStyleRepo,
) -> tuple[uuid.UUID, uuid.UUID]:
    """Insert a style + one version, set current. Returns
    ``(style_id, version_id)``."""
    style = WritingStyle(name="测试风格", owner_id=uuid.uuid4())
    style_id = style.id
    version = StyleVersion(
        writing_style_id=style_id,
        description="default",
        source="MANUAL",
    )
    style.current_version_id = version.id
    style_repo._styles[style_id] = style
    style_repo._versions[version.id] = version
    return style_id, version.id


def _seed_provider(llm_repo: _FakeLlmRepo) -> uuid.UUID:
    pid = uuid.uuid4()
    # The fake just needs to return non-None for the provider id.
    llm_repo._providers[pid] = object()
    return pid


def _make_cmd(*, style_id: uuid.UUID, provider_id: uuid.UUID) -> CreateTaskCommand:
    return CreateTaskCommand(
        topic="测试主题",
        max_reflection_rounds=2,
        web_search_enabled=False,
        use_knowledge_base=True,
        selected_material_ids=[],
        style_id=style_id,
        llm_provider_config_id=provider_id,
        created_by=uuid.uuid4(),
    )


# ---------------------------------------------------------------------
# Happy path: style_id resolves to current_version_id
# ---------------------------------------------------------------------


def test_create_task_resolves_style_id_to_current_version_id() -> None:
    """Wire-format: ``cmd.style_id`` is the style GROUP id. The handler
    resolves it to current_version_id and stores that on the task."""
    style_repo = _FakeStyleRepo()
    llm_repo = _FakeLlmRepo()
    style_id, version_id = _seed_style_with_current_version(style_repo)
    provider_id = _seed_provider(llm_repo)

    task_repo = _FakeTaskRepo()
    run_repo = _FakeRunRepo()
    h = CreateTaskHandler(task_repo, run_repo, style_repo, llm_repo)

    task, run = asyncio.run(h.handle(_make_cmd(style_id=style_id, provider_id=provider_id)))

    # The task pins the VERSION, not the group.
    assert task.style_version_id == version_id
    assert run.task_id == task.id
    assert run.run_index == 1
    assert run.status == "QUEUED"


def test_create_task_emits_task_queued() -> None:
    """The task is submitted to the queue immediately so the worker
    can pick it up via Celery send_task outside the handler."""
    style_repo = _FakeStyleRepo()
    llm_repo = _FakeLlmRepo()
    style_id, _v = _seed_style_with_current_version(style_repo)
    provider_id = _seed_provider(llm_repo)

    h = CreateTaskHandler(_FakeTaskRepo(), _FakeRunRepo(), style_repo, llm_repo)
    task, _ = asyncio.run(h.handle(_make_cmd(style_id=style_id, provider_id=provider_id)))

    assert task.status == "QUEUED"


# ---------------------------------------------------------------------
# Failure paths
# ---------------------------------------------------------------------


def test_create_task_unknown_style_raises_not_found() -> None:
    style_repo = _FakeStyleRepo()
    llm_repo = _FakeLlmRepo()
    _seed_provider(llm_repo)

    h = CreateTaskHandler(_FakeTaskRepo(), _FakeRunRepo(), style_repo, llm_repo)
    with pytest.raises(NotFoundError, match="style"):
        asyncio.run(
            h.handle(_make_cmd(style_id=uuid.uuid4(), provider_id=uuid.uuid4()))
        )


def test_create_task_style_with_null_current_version_raises_conflict() -> None:
    """B3: the style exists but its current_version_id is None
    (transient post-migration state). The handler MUST refuse to
    create a task — pinning a version is the whole point of the
    reversal. Returning a 500 or a silently-empty style would both
    be regressions of the original bug class."""
    style_repo = _FakeStyleRepo()
    llm_repo = _FakeLlmRepo()
    provider_id = _seed_provider(llm_repo)

    # Style with NO current version (transient state).
    style = WritingStyle(name="broken", owner_id=uuid.uuid4())
    if is_dataclass(style):
        object.__setattr__(style, "current_version_id", None)
    style_repo._styles[style.id] = style

    h = CreateTaskHandler(_FakeTaskRepo(), _FakeRunRepo(), style_repo, llm_repo)
    with pytest.raises(ConflictError, match="no current version"):
        asyncio.run(
            h.handle(_make_cmd(style_id=style.id, provider_id=provider_id))
        )


def test_create_task_style_with_zero_versions_raises_conflict() -> None:
    """Style exists, current_version_id is non-null, but no version
    row exists for that id. The handler's get_current_version returns
    None, and the same ConflictError fires."""
    style_repo = _FakeStyleRepo()
    llm_repo = _FakeLlmRepo()
    provider_id = _seed_provider(llm_repo)

    style = WritingStyle(
        name="dangling-pointer",
        owner_id=uuid.uuid4(),
        current_version_id=uuid.uuid4(),  # arbitrary UUID
    )
    style_repo._styles[style.id] = style  # but no version in _versions

    h = CreateTaskHandler(_FakeTaskRepo(), _FakeRunRepo(), style_repo, llm_repo)
    with pytest.raises(ConflictError, match="no current version"):
        asyncio.run(
            h.handle(_make_cmd(style_id=style.id, provider_id=provider_id))
        )


def test_create_task_unknown_provider_raises_not_found() -> None:
    style_repo = _FakeStyleRepo()
    llm_repo = _FakeLlmRepo()
    style_id, _v = _seed_style_with_current_version(style_repo)

    h = CreateTaskHandler(_FakeTaskRepo(), _FakeRunRepo(), style_repo, llm_repo)
    with pytest.raises(NotFoundError, match="llm_provider_config"):
        asyncio.run(
            h.handle(
                _make_cmd(style_id=style_id, provider_id=uuid.uuid4())
            )
        )


def test_create_task_rejects_max_reflection_rounds_below_one() -> None:
    """State-machine guard: max_reflection_rounds must be >= 1. The
    handler raises ConflictError (not ValidationError) so the frontend
    can show "round count out of range" without an HTTP 500."""
    style_repo = _FakeStyleRepo()
    llm_repo = _FakeLlmRepo()
    style_id, _v = _seed_style_with_current_version(style_repo)
    provider_id = _seed_provider(llm_repo)

    h = CreateTaskHandler(_FakeTaskRepo(), _FakeRunRepo(), style_repo, llm_repo)
    cmd = _make_cmd(style_id=style_id, provider_id=provider_id)
    cmd.max_reflection_rounds = 0
    with pytest.raises(ConflictError, match="max_reflection_rounds"):
        asyncio.run(h.handle(cmd))


# ---------------------------------------------------------------------
# B3 mini-regression: ensure task.style_version_id is the version, not
# the group
# ---------------------------------------------------------------------


def test_create_task_style_version_id_is_not_the_group_id() -> None:
    """Sanity: the task's ``style_version_id`` MUST be the version's
    id, not the style's id. Otherwise the FK would point at a style
    row, blowing the column-level FK constraint at INSERT time."""
    style_repo = _FakeStyleRepo()
    llm_repo = _FakeLlmRepo()
    style_id, version_id = _seed_style_with_current_version(style_repo)
    assert style_id != version_id, "test setup: group id and version id must differ"
    provider_id = _seed_provider(llm_repo)

    h = CreateTaskHandler(_FakeTaskRepo(), _FakeRunRepo(), style_repo, llm_repo)
    task, _ = asyncio.run(h.handle(_make_cmd(style_id=style_id, provider_id=provider_id)))

    assert task.style_version_id == version_id
    assert task.style_version_id != style_id
