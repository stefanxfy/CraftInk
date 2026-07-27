"""RetryTask command (US4 follow-up / FR-012-adjacent).

Re-queue a dead-end task (FAILED or CANCELLED) so a fresh TaskRun drives it
again. Steps:

1. Look up the task; raise ``NotFoundError`` if it doesn't exist.
2. If the task is not in ``ARTICLE_TASK_RETRYABLE_STATUSES`` (i.e. not
   FAILED / CANCELLED), raise ``ConflictError(NOT_RETRYABLE)``. The HTTP
   layer turns this into 409 so the UI can surface "only failed/cancelled
   tasks can be re-run".
3. Compute ``next_run_index = previous.run_index + 1`` (or 1 if no runs).
4. Insert a new ``TaskRun(status=QUEUED)`` and call ``task.retry()`` to
   flip the task back to ``QUEUED``. Params (topic, style, LLM, rounds,
   materials) are deliberately untouched.
5. Emit ``TASK_RETRIED`` via ``publish_task_event``. The event carries
   ``previous_run_id`` + ``new_run_id`` so the WS feed and audit log
   show the re-run as a distinct attempt.
6. Enqueue the worker (``app.worker.tasks.run_task.run_task_run``) and
   persist the resulting Celery ``AsyncResult.id`` on the new run so a
   future Cancel can ``control.revoke`` it.

The Celery kick mirrors ``create_task`` exactly so the worker's view of
the task is identical regardless of whether it was a fresh create or a
retry. ``Idempotency-Key`` is honoured at the route layer (caller
retries with the same key collapse to the cached response instead of
spawning a second run).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from loguru import logger

from app.adapters.events.envelope import build_envelope
from app.domain.shared.errors import ConflictError, NotFoundError
from app.domain.task.article_task import ARTICLE_TASK_RETRYABLE_STATUSES
from app.domain.task.task_run import TaskRun


@dataclass
class RetryTaskCommand:
    task_id: uuid.UUID


class RetryTaskHandler:
    def __init__(self, task_repo, run_repo, event_store, publisher=None) -> None:
        self._task_repo = task_repo
        self._run_repo = run_repo
        self._event_store = event_store
        self._publisher = publisher

    async def handle(self, cmd: RetryTaskCommand) -> tuple[TaskRun, uuid.UUID]:
        """Return ``(new_run, new_run_id)``.

        ``new_run_id`` is exposed alongside the domain entity so the route
        layer can keep its response shape (``{data: {id, run_id, status}}``)
        without re-querying the repo.
        """
        task = await self._task_repo.get(cmd.task_id)
        if task is None:
            raise NotFoundError(
                f"task {cmd.task_id} not found",
                details={"task_id": str(cmd.task_id)},
            )

        if task.status not in ARTICLE_TASK_RETRYABLE_STATUSES:
            raise ConflictError(
                f"task in status {task.status} cannot be retried; "
                "only FAILED and CANCELLED tasks are retryable",
                code="NOT_RETRYABLE",
                details={
                    "task_id": str(cmd.task_id),
                    "status": task.status,
                    "allowed": sorted(ARTICLE_TASK_RETRYABLE_STATUSES),
                },
            )

        previous = await self._run_repo.latest_for_task(cmd.task_id)
        next_index = (previous.run_index + 1) if previous else 1

        new_run = TaskRun(
            task_id=task.id,
            run_index=next_index,
            status="QUEUED",
        )

        # Order matters: re-queue first so the state machine owns the
        # transition, then persist the new run + task update. The run is
        # inserted before the task status flip on the wire (the celery
        # kick below is the last thing), but both rows land in the same
        # transaction.
        task.retry()
        await self._run_repo.add(new_run)
        await self._task_repo.update(task)

        # Emit TASK_RETRIED so the WS feed shows the user that the retry
        # happened. Failure to publish does NOT roll back the retry — the
        # DB state is authoritative, same policy as cancel.
        from app.infrastructure.events.publish import publish_task_event

        envelope = build_envelope(
            type_="TASK_RETRIED",
            task_id=cmd.task_id,
            run_id=new_run.id,
            sequence=0,  # overridden by EventStore.append (SERIAL PK)
            payload={
                "previous_run_id": str(previous.id) if previous else None,
                "new_run_id": str(new_run.id),
                "new_run_index": new_run.run_index,
                "task_status": task.status,
            },
        )
        await publish_task_event(
            envelope,
            event_store=self._event_store,
            publisher=self._publisher,
        )

        # Enqueue the worker. Mirrors CreateTaskHandler's send_task call
        # so cancel/revoke semantics are uniform (US4 T094).
        try:
            from app.infrastructure.celery.app import celery_app

            result = celery_app.send_task(
                "app.worker.tasks.run_task.run_task_run",
                args=[str(task.id), str(new_run.id)],
            )
            if result and result.id:
                new_run.celery_task_id = result.id
                await self._run_repo.update(new_run)
        except Exception as exc:  # noqa: BLE001
            # Broker outage must NOT undo the retry — the row is queued
            # in DB and an operator can re-kick. Logged and swallowed.
            logger.warning(
                "retry: celery send_task failed for task={} run={}: {}",
                task.id,
                new_run.id,
                exc,
            )

        return new_run, new_run.id