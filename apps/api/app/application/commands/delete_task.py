"""DeleteTask command — hard-delete a task + cascade.

This is a single-purpose command (no event publication, no retry
orchestration) intentionally mirroring the slim shape of
``cancel_task.py`` minus the celery revoke + TASK_CANCELLED event work.
The repo layer owns the cascade ordering; the handler is just glue
between the domain guard and the persistence-level atomic delete.

Three things can go wrong:

1. Task doesn't exist → ``NotFoundError`` (route → 404).
2. Task is in a non-deletable state (COMPLETED / DRAFT / RUNNING / etc.)
   → ``IllegalStateTransition`` raised by ``ArticleTask.delete()``
   (route → 409). UI should pre-filter, but we double-check at the
   domain so a stale list cache can't slip through.

Success returns ``None``. The route layer responds 204 No Content.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.shared.errors import NotFoundError


@dataclass
class DeleteTaskCommand:
    task_id: uuid.UUID


class DeleteTaskHandler:
    def __init__(self, task_repo) -> None:
        self._task_repo = task_repo

    async def handle(self, cmd: DeleteTaskCommand) -> None:
        task = await self._task_repo.get(cmd.task_id)
        if task is None:
            raise NotFoundError(
                f"task {cmd.task_id} not found",
                details={"task_id": str(cmd.task_id)},
            )
        # Domain-level state guard. Raises IllegalStateTransition (409)
        # when the task is not in {FAILED, CANCELLED}. The check is the
        # single source of truth — the persistence layer trusts it.
        task.delete()

        deleted = await self._task_repo.delete(cmd.task_id)
        if not deleted:
            # Race window: the row was visible at ``get`` time but gone
            # before delete. Treat as 404 to keep semantics stable.
            raise NotFoundError(
                f"task {cmd.task_id} not found",
                details={"task_id": str(cmd.task_id)},
            )
        return None
