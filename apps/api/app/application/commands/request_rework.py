"""RequestRework — explicit rework path (FR-017)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from loguru import logger

from app.domain.shared.errors import NotFoundError, ValidationError
from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import TaskRun, ArticleVersion, RUN_TERMINAL_STATUSES


@dataclass
class RequestReworkCommand:
    article_version_id: uuid.UUID
    requested_reflection_rounds: int
    rework_suggestion: str = ""
    llm_provider_config_id: uuid.UUID | None = None
    # 可选: 返工时切换分段生成模式 (None=沿用 task 当前值)。与
    # llm_provider_config_id 同模式 —— 写到 task 上让后续 run 继承。
    paragraph_mode: bool | None = None


class RequestReworkHandler:
    def __init__(
        self, task_repo, run_repo, version_repo, event_store, publisher=None, llm_repo=None
    ) -> None:
        self._task_repo = task_repo
        self._run_repo = run_repo
        self._version_repo = version_repo
        self._event_store = event_store
        self._publisher = publisher  # default = publish_task_event's selection
        # Optional — only required when a rework switches the LLM provider
        # (validated against the provider table before writing onto the task).
        self._llm_repo = llm_repo

    async def handle(self, cmd: RequestReworkCommand) -> TaskRun:
        if not 1 <= cmd.requested_reflection_rounds <= 5:
            raise ValidationError("requested_reflection_rounds must be 1..5")

        version = await self._version_repo.get(cmd.article_version_id)
        if version is None:
            raise NotFoundError(f"article version {cmd.article_version_id} not found")

        task = await self._task_repo.get(version.task_id)
        if task is None:
            raise NotFoundError(f"task {version.task_id} not found")

        previous = await self._run_repo.latest_for_task(task.id)
        # Mirror cancel_task / SubmitReviewHandler: terminalize the
        # outgoing RUNNING run before queuing the next one. Without
        # this, every rework leaked a sibling "永远生成中" row — same
        # class of bug as the approve path. Idempotent for already-
        # terminal rows (legacy data, retry-after-cancel).
        if previous is not None and previous.status not in RUN_TERMINAL_STATUSES:
            previous.complete()
            await self._run_repo.update(previous)
        next_index = (previous.run_index + 1) if previous else 1

        new_run = TaskRun(task_id=task.id, run_index=next_index, status="QUEUED")
        task.request_rework()
        new_run_task_state = task.status  # REWORKING
        task.max_reflection_rounds = cmd.requested_reflection_rounds
        # Optional provider switch on rework — mirrors max_reflection_rounds:
        # written onto the task so the worker's _resolve_provider picks it up
        # for this and subsequent runs (no per-run override, no schema change).
        if cmd.llm_provider_config_id is not None:
            if self._llm_repo is None:
                raise ValidationError("llm_repo is required to switch provider on rework")
            provider = await self._llm_repo.get(cmd.llm_provider_config_id)
            if provider is None:
                raise NotFoundError(
                    f"llm_provider_config {cmd.llm_provider_config_id} not found",
                    details={"llm_provider_config_id": str(cmd.llm_provider_config_id)},
                )
            task.llm_provider_config_id = cmd.llm_provider_config_id
        # 可选: 返工时切换分段生成模式 (None=沿用 task 当前值)。
        if cmd.paragraph_mode is not None:
            task.paragraph_mode = cmd.paragraph_mode
        task.reenter_queue()

        await self._run_repo.add(new_run)
        await self._task_repo.update(task)

        # Broadcast the rework request (Gap B): a new run was spun up and the
        # task re-entered the queue — other tabs / the WS live feed should
        # see the transition without relying solely on the frontend mutation.
        from app.adapters.events.envelope import build_envelope
        from app.infrastructure.events.publish import publish_task_event

        await publish_task_event(
            build_envelope(
                type_="TASK_REWORK_REQUESTED",
                task_id=task.id,
                run_id=new_run.id,
                sequence=0,  # overridden by EventStore.append
                payload={
                    "new_run_id": str(new_run.id),
                    "run_index": new_run.run_index,
                    "requested_reflection_rounds": cmd.requested_reflection_rounds,
                    "rework_suggestion": cmd.rework_suggestion,
                    "task_status": task.status,
                },
            ),
            event_store=self._event_store,
            publisher=self._publisher,
        )

        # Enqueue the worker. Mirrors retry_task's / create_task's
        # send_task — without this the rework run is created QUEUED but
        # never driven, so it sits in the queue forever ("提交返工但一直
        # 排队中"). The handler does NOT own the run-lifecycle start
        # (run_draft_only does that in its first transaction); it only
        # kicks the Celery task.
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
            # Broker outage must NOT undo the rework — the row is queued
            # in DB and an operator can re-kick. Logged and swallowed.
            logger.warning(
                "rework: celery send_task failed for task={} run={}: {}",
                task.id,
                new_run.id,
                exc,
            )

        return new_run
