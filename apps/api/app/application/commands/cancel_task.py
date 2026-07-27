"""CancelTask command (US4 / T094 / FR-021 / contracts/README §4 Idempotency-Key).

A cancellation performs four steps in order:

1. Look up the task; raise ``NotFoundError`` if it doesn't exist.
2. If the task is already terminal (``COMPLETED`` / ``CANCELLED`` / ``FAILED``),
   raise ``ConflictError(ALREADY_TERMINAL)`` so the caller can distinguish a
   duplicate retry from a successful cancel. The HTTP layer catches this and
   still returns 200 with the current status when an ``Idempotency-Key`` is
   supplied — that is what makes the endpoint safely retryable.
3. Flip ``ArticleTask.status → CANCELLED`` and the latest ``TaskRun`` to
   ``CANCELLED`` (both via the domain's state machine).
4. If the run has a ``celery_task_id``, call
   ``celery_app.control.revoke(celery_task_id, terminate=True, signal='SIGTERM')``
   to ask the worker to abandon its current node.
5. Emit ``TASK_CANCELLED`` via ``publish_task_event`` (the EventStore-backed
   helper from Step 3). Failure to publish does NOT roll back the cancel.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from loguru import logger

from app.adapters.events.envelope import build_envelope
from app.domain.shared.errors import ConflictError, NotFoundError
from app.domain.task.article_task import ARTICLE_TASK_TERMINAL_STATUSES
from app.domain.task.task_run import RUN_TERMINAL_STATUSES


@dataclass
class CancelTaskCommand:
    task_id: uuid.UUID
    reason: str | None = None


class CancelTaskHandler:
    def __init__(self, task_repo, run_repo, event_store, publisher=None) -> None:
        self._task_repo = task_repo
        self._run_repo = run_repo
        self._event_store = event_store
        self._publisher = publisher  # default = publish_task_event's module singleton

    async def handle(self, cmd: CancelTaskCommand):
        task = await self._task_repo.get(cmd.task_id)
        if task is None:
            raise NotFoundError(
                f"task {cmd.task_id} not found",
                details={"task_id": str(cmd.task_id)},
            )
        if task.status in ARTICLE_TASK_TERMINAL_STATUSES:
            # Idempotency guard: a duplicate cancel returns ConflictError so
            # the route layer can decide whether to honour the cached
            # response (Idempotency-Key hit) or surface the 409.
            raise ConflictError(
                f"task already terminal: {task.status}",
                code="ALREADY_TERMINAL",
                details={"task_id": str(cmd.task_id), "status": task.status},
            )

        run = await self._run_repo.latest_for_task(cmd.task_id)

        task.cancel()
        await self._task_repo.update(task)

        revoked = False
        if run is not None and run.status not in RUN_TERMINAL_STATUSES:
            run.cancel()
            await self._run_repo.update(run)
            if run.celery_task_id:
                try:
                    from app.infrastructure.celery.app import celery_app

                    celery_app.control.revoke(
                        run.celery_task_id,
                        terminate=True,
                        signal="SIGTERM",
                    )
                    revoked = True
                    logger.info(
                        "cancel: revoked celery task={} for run={} task={}",
                        run.celery_task_id,
                        run.id,
                        cmd.task_id,
                    )
                except Exception as exc:  # noqa: BLE001
                    # Revoke failures must NOT undo the cancel: the DB state
                    # is authoritative. Logged and swallowed; the worker will
                    # still see CANCELLED on its next checkpoint.
                    logger.warning(
                        "cancel: revoke failed for task={} run={} celery_task_id={}: {}",
                        cmd.task_id,
                        run.id if run else None,
                        run.celery_task_id if run else None,
                        exc,
                    )

        # Emit TASK_CANCELLED through the canonical helper. Step 3 owns
        # this; if it's somehow missing (test or pre-deploy) we fail
        # loudly rather than silently dropping the event (the previous
        # stub masked an entire class of bugs).
        from app.infrastructure.events.publish import publish_task_event

        envelope = build_envelope(
            type_="TASK_CANCELLED",
            task_id=cmd.task_id,
            run_id=run.id if run is not None else None,
            sequence=0,  # overridden by EventStore.append (SERIAL PK)
            payload={
                "reason": cmd.reason,
                "celery_revoked": revoked,
                "task_status": task.status,
            },
        )
        await publish_task_event(
            envelope,
            event_store=self._event_store,
            publisher=self._publisher,
        )

        return task
