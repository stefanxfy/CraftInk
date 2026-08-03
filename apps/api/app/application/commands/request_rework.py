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
    # 可选: 勾选「诊断并进化写作风格」时 fan-out 异步诊断任务 (self-evolving
    # style)。诊断不阻塞返工 run; 见 diagnose_style_run Celery task。
    diagnose_style: bool = False
    # diagnose_style=True 时人工选中的段落锚点; None/空 = 传全文。
    diagnose_paragraph_ids: list[str] | None = None
    # US5 self-evolving — diagnose-style per-call LLM override. Tri-state:
    #   None → fan-out falls through to the task's pinned provider
    #          + provider-construction-time thinking payload
    #          (byte-identical to today's behaviour).
    #   value → fan-out forwards the override into the diagnose_style_run
    #           worker; validation here so the route raises 404/422 BEFORE
    #           the rework commits (no half-committed rework + broken diag).
    diagnose_provider_id: uuid.UUID | None = None
    diagnose_enable_thinking: bool | None = None
    # AC-14 — the WritingStyleVersion whose description is the diagnosis
    # BASELINE. None/omitted → worker falls back to ``task.style_version_id``
    # (byte-identical pre-existing behaviour). An explicit uuid is validated
    # (404 missing, 422 cross-style) BEFORE the rework commits and forwarded
    # to the worker as a trailing Celery arg.
    diagnose_style_version_id: uuid.UUID | None = None


class RequestReworkHandler:
    def __init__(
        self,
        task_repo,
        run_repo,
        version_repo,
        event_store,
        publisher=None,
        llm_repo=None,
        style_repo=None,
    ) -> None:
        self._task_repo = task_repo
        self._run_repo = run_repo
        self._version_repo = version_repo
        self._event_store = event_store
        self._publisher = publisher  # default = publish_task_event's selection
        # Optional — only required when a rework switches the LLM provider
        # (validated against the provider table before writing onto the task).
        self._llm_repo = llm_repo
        # Optional — only required when diagnose_style=True (AC-14): resolves
        # + validates the baseline WritingStyleVersion before the rework
        # commits, so a broken diagnosis never half-commits a rework.
        self._style_repo = style_repo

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

        # US5 self-evolving — validate diagnose-style provider override BEFORE
        # the rework commits. Mirrors the llm_provider_config_id branch
        # above (404 on miss, 422 on inactive) so the route fails cleanly
        # rather than committing the rework + letting the worker raise.
        # Inactive guard rejects providers the admin has switched off so the
        # diagnosis can't be silently routed through a disabled config.
        # Validation runs regardless of ``diagnose_style`` — a future caller
        # passing an override without the flag (still a contract bug) is
        # caught here rather than at the (unreachable) fan-out site.
        if cmd.diagnose_provider_id is not None:
            if self._llm_repo is None:
                raise ValidationError(
                    "llm_repo is required when diagnose_provider_id is set"
                )
            diag_provider = await self._llm_repo.get(cmd.diagnose_provider_id)
            if diag_provider is None:
                raise NotFoundError(
                    f"llm_provider_config {cmd.diagnose_provider_id} not found",
                    details={
                        "diagnose_provider_id": str(cmd.diagnose_provider_id)
                    },
                )
            if not diag_provider.is_active:
                raise ValidationError(
                    f"llm_provider_config {cmd.diagnose_provider_id} is inactive",
                    details={
                        "diagnose_provider_id": str(cmd.diagnose_provider_id)
                    },
                )

        # AC-14 — resolve + validate the diagnosis baseline style version
        # BEFORE the rework commits (same window as the provider pre-flight
        # above). A broken baseline (deleted version / cross-style pick)
        # fails cleanly here rather than committing the rework + letting the
        # worker degrade. ``diagnose_base_version_id`` is carried to the
        # fan-out as a trailing Celery arg; the worker re-validates against
        # delete races. Skipped entirely when diagnosis is off.
        diagnose_base_version_id: uuid.UUID | None = None
        if cmd.diagnose_style:
            if self._style_repo is None:
                raise ValidationError(
                    "style_repo is required when diagnose_style is set"
                )
            from app.application.style_version_validation import (
                resolve_diagnose_base_style_version,
            )

            base_version, reason = await resolve_diagnose_base_style_version(
                self._style_repo,
                pinned_version_id=task.style_version_id,
                requested_version_id=cmd.diagnose_style_version_id,
            )
            if reason in {"pin_not_found", "not_found"}:
                raise NotFoundError(
                    "diagnose baseline writing style version not found",
                    details={
                        "diagnose_style_version_id": str(
                            cmd.diagnose_style_version_id
                            or task.style_version_id
                        )
                    },
                )
            if reason == "cross_style":
                raise ValidationError(
                    "diagnose_style_version_id must belong to the task's "
                    "writing style",
                    details={
                        "diagnose_style_version_id": str(
                            cmd.diagnose_style_version_id
                        )
                    },
                )
            diagnose_base_version_id = base_version.id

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

        # Self-evolving style: if the human checked「诊断并进化写作风格」, fan
        # out an ASYNC diagnosis task. It does NOT block the rework run
        # (separate Celery task + transaction). Failure is logged + swallowed
        # — the rework already succeeded; the user re-triggers if needed.
        if cmd.diagnose_style:
            import json as _json

            try:
                from app.infrastructure.celery.app import celery_app

                # US5 self-evolving — forward per-call provider + thinking
                # overrides as JSON-encoded positional args. Worker
                # ``diagnose_style_run`` parses them (null / "" → no
                # override → byte-identical pre-existing path).
                # AC-14 — append the validated baseline version id as a
                # TRAILING arg (args[5]); never reorder the first five, so
                # in-flight 5-arg Celery messages still execute. None here
                # is impossible (diagnose_style path resolved it above), but
                # the guard keeps the contract explicit.
                celery_app.send_task(
                    "app.worker.tasks.diagnose_style.diagnose_style_run",
                    args=[
                        str(task.id),
                        str(cmd.article_version_id),
                        _json.dumps(cmd.diagnose_paragraph_ids),
                        _json.dumps(
                            str(cmd.diagnose_provider_id)
                            if cmd.diagnose_provider_id is not None
                            else None
                        ),
                        _json.dumps(cmd.diagnose_enable_thinking),
                        _json.dumps(
                            str(diagnose_base_version_id)
                            if diagnose_base_version_id is not None
                            else None
                        ),
                    ],
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "rework: diagnose_style fan-out failed for task={}: {}",
                    task.id,
                    exc,
                )

        return new_run
