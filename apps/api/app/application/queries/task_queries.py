"""Task queries — single-task detail only.

The list / paginated query was extracted into ``list_tasks`` so its
Protocol-aware signature (``search`` / ``count``) lives next to the
query object that drives it. The FastAPI route imports both modules
side-by-side; backward-compatible re-exports keep any legacy callers
working:

    from app.application.queries.task_queries import ListTasksQuery  # noqa: F401
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import ArticleVersion, TaskRun


# Re-export so existing imports continue to resolve during the migration.
from app.application.queries.list_tasks import (  # noqa: E402,F401
    ListTasksQuery,
    ListTasksHandler,
    SORT_WHITELIST,
    ORDER_WHITELIST,
)


@dataclass
class GetTaskDetailQuery:
    task_id: uuid.UUID


class GetTaskDetailHandler:
    def __init__(self, task_repo, run_repo, version_repo) -> None:
        self._task_repo = task_repo
        self._run_repo = run_repo
        self._version_repo = version_repo

    async def handle(
        self, query: GetTaskDetailQuery
    ) -> tuple[ArticleTask, TaskRun | None, ArticleVersion | None] | None:
        task = await self._task_repo.get(query.task_id)
        if task is None:
            return None
        run = await self._run_repo.latest_for_task(task.id)
        # latest_version is task-wide (highest version_index across all runs),
        # NOT scoped to the latest run. A rework creates a new run before its
        # draft produces a version, so latest_for_run(run.id) would return None
        # mid-rework and the detail page's "最新正文" card would blank out
        # instead of continuing to show the previous version's body.
        # version_index is task-wide monotonic (see _persist._next_version_index).
        version = await self._version_repo.latest_for_task(task.id)
        return task, run, version
