"""Task domain repository ports."""
from __future__ import annotations

import uuid
from typing import Protocol

from app.domain.task.article_task import ArticleTask
from app.domain.task.reflection import ReflectionRound
from app.domain.task.stage import TaskRunStage
from app.domain.task.review import Review
from app.domain.task.task_run import ArticleVersion, TaskRun


class TaskRepository(Protocol):
    async def add(self, task: ArticleTask) -> None: ...
    async def get(self, task_id: uuid.UUID) -> ArticleTask | None: ...
    async def update(self, task: ArticleTask) -> None: ...
    async def list_by_status(
        self, status: str, limit: int = 50, offset: int = 0
    ) -> list[ArticleTask]: ...
    async def search(
        self,
        *,
        statuses: list[str] | None,
        keyword: str | None,
        sort: str,
        order: str,
        limit: int,
        offset: int,
    ) -> list[ArticleTask]:
        """US4 / T095 paginated search.

        ``statuses`` is an explicit list (or None for "any status"). An empty
        list returns no rows (the route layer normalises UI's empty filter
        into a no-op). ``keyword`` performs an ILIKE match on ``topic``;
        pass None to skip. ``sort`` is constrained to a whitelist in the
        adapter (raising ``ValidationError`` on unknown fields). ``order``
        is ``asc`` or ``desc`` (also whitelisted in the adapter).
        """
        ...

    async def count(
        self,
        *,
        statuses: list[str] | None,
        keyword: str | None,
    ) -> int:
        """Total rows matching the same filter as ``search`` — used by the
        HTTP layer to populate ``meta.total`` for the pager UI."""
        ...


class TaskRunRepository(Protocol):
    async def add(self, run: TaskRun) -> None: ...
    async def get(self, run_id: uuid.UUID) -> TaskRun | None: ...
    async def latest_for_task(self, task_id: uuid.UUID) -> TaskRun | None: ...
    async def list_for_task(self, task_id: uuid.UUID) -> list[TaskRun]: ...
    async def update(self, run: TaskRun) -> None: ...


class ArticleVersionRepository(Protocol):
    async def add(self, version: ArticleVersion) -> None: ...
    async def get(self, version_id: uuid.UUID) -> ArticleVersion | None: ...
    async def latest_for_run(self, run_id: uuid.UUID) -> ArticleVersion | None: ...
    async def list_for_task(self, task_id: uuid.UUID) -> list[ArticleVersion]: ...


class ReviewRepository(Protocol):
    async def add(self, review: Review) -> None: ...
    async def list_for_version(self, version_id: uuid.UUID) -> list[Review]: ...
    async def list_for_writer(self, writer_id: uuid.UUID) -> list[Review]: ...


class ReflectionRoundRepository(Protocol):
    """Persistence for the LangGraph reflection loop (US5 / FR-013).

    A round captures one pass of `Reflect → Rewrite` and is the unit the
    UI timeline + the StopConditionRouter inspect. The FK to ``task_runs``
    is what binds rounds to a specific execution; ``article_version_id`` is
    nullable because a round may exist for the *current* version (about to
    be replaced by the rewrite) rather than a frozen historical one.
    """

    async def add(self, round: ReflectionRound) -> None: ...
    async def get(self, round_id: uuid.UUID) -> ReflectionRound | None: ...
    async def list_for_run(self, run_id: uuid.UUID) -> list[ReflectionRound]: ...
    async def list_for_version(self, version_id: uuid.UUID) -> list[ReflectionRound]: ...
    async def latest_for_run(self, run_id: uuid.UUID) -> ReflectionRound | None: ...


class TaskRunStageRepository(Protocol):
    """Persistence for per-actor run stages (refresh-resilient timeline).

    A stage row is created RUNNING at the start of an actor node and
    updated to COMPLETED (with ``reasoning_content`` + ``result_summary``)
    when the actor finishes. ``stage_key`` is run-unique so a node
    re-resolves its own row across the two-phase write.
    """

    async def add(self, stage: TaskRunStage) -> None: ...
    async def get(self, stage_id: uuid.UUID) -> TaskRunStage | None: ...
    async def get_by_key(self, run_id: uuid.UUID, stage_key: str) -> TaskRunStage | None: ...
    async def list_for_run(self, run_id: uuid.UUID) -> list[TaskRunStage]: ...
    async def update(self, stage: TaskRunStage) -> None: ...
