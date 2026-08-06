"""CreateTask command (US1 / FR-009 / FR-019 / US4 / T094 / T095).

A successful create yields a fresh ArticleTask + its first TaskRun. The run
gets a `celery_task_id` written back from the Celery `AsyncResult.id` of the
enqueued ``run_task_run`` worker task — CancelTaskHandler uses that id to
``control.revoke`` the in-flight worker on cancellation (FR-021).

**2026-07-29 style-version reversal (B3 fix).** The wire-format
``cmd.style_id`` is the *style group's* id (same as before — frontend
unchanged). The handler resolves it to the style's ``current_version_id``
and pins that version on the task (``article_tasks.style_version_id``).
If the style has no current version (shouldn't happen post-create, but
the migration backfill or a manual DB poke could leave it NULL), the
handler raises ``ConflictError`` (409) — every article task MUST carry
a concrete version snapshot so the drafter's system message has a
single source of truth (no more silent-empty-style from the old
``WritingStyle.description`` vs the dropped ``StyleVersion.description``
mismatch).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.shared.errors import ConflictError, NotFoundError
from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import TaskRun


@dataclass
class CreateTaskCommand:
    topic: str
    max_reflection_rounds: int
    web_search_enabled: bool
    use_knowledge_base: bool
    selected_material_ids: list[uuid.UUID]
    # Style GROUP id (not version id). Handler resolves to current_version_id.
    style_id: uuid.UUID
    llm_provider_config_id: uuid.UUID
    created_by: uuid.UUID
    paragraph_mode: bool = False
    writing_guidance: str = ""
    # Phase C / C6: retrieval mode. True = seed_retrieve ships the full
    # selected-material corpus into the first HumanMessage (current
    # behaviour, default). False = the runner uses HybridRetriever on
    # each retrieval_queries tool call (required for R2 / R3).
    full_inject: bool = True


class CreateTaskHandler:
    def __init__(self, task_repo, run_repo, style_repo, llm_repo) -> None:
        self._task_repo = task_repo
        self._run_repo = run_repo
        self._style_repo = style_repo
        self._llm_repo = llm_repo

    async def handle(self, cmd: CreateTaskCommand) -> tuple[ArticleTask, TaskRun]:
        if cmd.max_reflection_rounds < 1:
            raise ConflictError(
                "max_reflection_rounds must be >= 1",
                details={"value": cmd.max_reflection_rounds},
            )

        # B3 fix: resolve style GROUP id → its current VERSION. Reads the
        # style row (no description; that's on the version now), then
        # resolves the version via the same style row so the join cost is
        # one extra round-trip we already pay. Step 5 (draft_only) reads
        # the SAME version back when the task runs, so pin vs current is
        # consistent at create-time.
        style = await self._style_repo.get_style(cmd.style_id)
        if style is None:
            raise NotFoundError(
                f"style {cmd.style_id} not found",
                details={"style_id": str(cmd.style_id)},
            )
        current_version = await self._style_repo.get_current_version(cmd.style_id)
        if current_version is None:
            # Style exists but has NULL current_version_id. The 0014
            # backfill keeps this invariant (DO block raises if any NULL
            # survives the upgrade), so this is a runtime anomaly worth
            # surfacing as 409 rather than a default-to-anything silent
            # path. The user can resolve it by editing the style (which
            # sets a current version via the add-version route).
            raise ConflictError(
                f"style {cmd.style_id} has no current version; "
                "edit the style once to materialise a default version",
                details={
                    "style_id": str(cmd.style_id),
                    "remediation": (
                        "POST /v1/styles/{style_id}/versions with "
                        "{\"description\": \"...\"} then PATCH "
                        ".../versions/{vid}/current"
                    ),
                },
            )

        provider = await self._llm_repo.get(cmd.llm_provider_config_id)
        if provider is None:
            raise NotFoundError(
                f"llm_provider_config {cmd.llm_provider_config_id} not found",
                details={"llm_provider_config_id": str(cmd.llm_provider_config_id)},
            )

        task = ArticleTask(
            topic=cmd.topic,
            max_reflection_rounds=cmd.max_reflection_rounds,
            web_search_enabled=cmd.web_search_enabled,
            use_knowledge_base=cmd.use_knowledge_base,
            selected_material_ids=cmd.selected_material_ids,
            style_version_id=current_version.id,
            llm_provider_config_id=cmd.llm_provider_config_id,
            paragraph_mode=cmd.paragraph_mode,
            writing_guidance=cmd.writing_guidance,
            full_inject=cmd.full_inject,
            created_by=cmd.created_by,
            status="QUEUED",
        )
        task.submit_to_queue()
        await self._task_repo.add(task)

        run = TaskRun(
            task_id=task.id,
            run_index=1,
            status="QUEUED",
        )
        await self._run_repo.add(run)

        return task, run
