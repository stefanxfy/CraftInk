"""SubmitReview command (US1 / FR-016 / FR-018 / SC-010)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.shared.errors import ConflictError, NotFoundError, ValidationError
from app.domain.task.review import Review, decide_review
from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import ArticleVersion, RUN_TERMINAL_STATUSES


@dataclass
class SubmitReviewCommand:
    article_version_id: uuid.UUID
    reviewer_id: uuid.UUID
    score: int
    comment: str = ""
    rating_detail: dict | None = None
    decision: str = ""
    rework_suggestion: str | None = None
    requested_reflection_rounds: int | None = None


class SubmitReviewHandler:
    def __init__(self, task_repo, run_repo, version_repo, review_repo, event_store, publisher=None) -> None:
        self._task_repo = task_repo
        self._run_repo = run_repo
        self._version_repo = version_repo
        self._review_repo = review_repo
        self._event_store = event_store
        self._publisher = publisher  # default = publish_task_event's selection

    async def handle(self, cmd: SubmitReviewCommand) -> tuple[Review, str]:
        version = await self._version_repo.get(cmd.article_version_id)
        if version is None:
            raise NotFoundError(f"article version {cmd.article_version_id} not found")

        if version.task_id is None:
            raise ConflictError("article version missing task_id")

        task = await self._task_repo.get(version.task_id)
        if task is None:
            raise NotFoundError(f"task {version.task_id} not found")

        # Reviews are only accepted while the task is awaiting human judgement.
        # Any other state means the review is racing the workflow and must fail.
        if task.status != "WAITING_REVIEW":
            from app.domain.shared.errors import IllegalStateTransition

            raise IllegalStateTransition(
                f"task {task.id} is in {task.status}, reviews only accepted in WAITING_REVIEW",
                details={"from": task.status, "expected": "WAITING_REVIEW"},
            )

        if cmd.rating_detail is None:
            cmd.rating_detail = {}

        review = Review(
            article_version_id=cmd.article_version_id,
            reviewer_id=cmd.reviewer_id,
            score=cmd.score,
            comment=cmd.comment,
            rating_detail=cmd.rating_detail,
            decision=cmd.decision or decide_review(cmd.score),
            rework_suggestion=cmd.rework_suggestion,
            requested_reflection_rounds=cmd.requested_reflection_rounds,
        )

        if review.decision == "REQUEST_REWORK" and cmd.rework_suggestion:
            review.with_rework_plan(cmd.rework_suggestion, cmd.requested_reflection_rounds or 2)

        await self._review_repo.add(review)

        # Transition the workflow.
        # - APPROVE: task → COMPLETED, version → COMPLETED (single pass → done).
        # - REQUEST_REWORK: task stays in WAITING_REVIEW; the explicit
        #   RequestRework command is what spins up the new Run. This keeps
        #   the review submission atomic and lets the caller decide whether
        #   to actually re-launch the workflow (e.g. UI may want to prompt
        #   for rework_suggestion first).
        if review.is_pass:
            task.approve()
            version.complete()
            await self._task_repo.update(task)
            await self._version_repo.update(version)
            # Mirror the cancel_task pattern: terminalize the current
            # TaskRun so the run-history panel reflects reality. Without
            # this, an APPROVE on a RUNNING run left the row stuck at
            # RUNNING forever ("运行历史 v1 生成中" bug), because the
            # graph pauses the run for review but only ``cancel`` /
            # ``fail`` paths ever stamped a terminal status. Idempotent:
            # already-terminal runs (legacy data, retry-after-cancel) are
            # skipped so ``finished_at`` is never re-stamped.
            run = await self._run_repo.get(version.run_id)
            if run is not None and run.status not in RUN_TERMINAL_STATUSES:
                run.complete()
                await self._run_repo.update(run)

        # Broadcast the review outcome (Gap B). Previously this command
        # emitted no event, so other tabs / sessions and the WS live feed
        # never saw the WAITING_REVIEW → COMPLETED transition — the same
        # session was refreshed only by the frontend mutation. REVIEW_SUBMITTED
        # always fires; TASK_COMPLETED only on an approving pass.
        from app.adapters.events.envelope import build_envelope
        from app.infrastructure.events.publish import publish_task_event

        await publish_task_event(
            build_envelope(
                type_="REVIEW_SUBMITTED",
                task_id=task.id,
                run_id=version.run_id,
                sequence=0,  # overridden by EventStore.append
                payload={
                    "review_id": str(review.id),
                    "score": review.score,
                    "decision": review.decision,
                    "task_status": task.status,
                },
            ),
            event_store=self._event_store,
            publisher=self._publisher,
        )
        if review.is_pass:
            await publish_task_event(
                build_envelope(
                    type_="TASK_COMPLETED",
                    task_id=task.id,
                    run_id=version.run_id,
                    sequence=0,
                    payload={"review_id": str(review.id), "task_status": task.status},
                ),
                event_store=self._event_store,
                publisher=self._publisher,
            )
        return review, task.status
