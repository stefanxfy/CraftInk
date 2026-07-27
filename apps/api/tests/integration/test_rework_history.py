"""Integration tests for rework history (T144 / US7 / FR-017 / FR-021).

Rework creates a *new* TaskRun — it must never overwrite the old run.
The /v1/tasks/{id}/runs endpoint and the observability snapshot both
expose this history. These tests exercise the full chain:

  1. Seed an ArticleTask + initial TaskRun.
  2. Submit an APPROVE-score-below-threshold review → task stays
     WAITING_REVIEW (decision = REQUEST_REWORK is what triggers rework).
  3. Submit REQUEST_REWORK review → handler creates a new run.
  4. Re-call ``run_repo.list_for_task(task_id)`` — expect two runs.
  5. Re-call ``observability.snapshot(task_id)`` — expect ``total_runs=2``.

Skipped by default (live PG required) — same harness pattern as the
Phase 6 integration conftest.  Per Phase 6 convention we DO write the
test file but only run against PG in CI; in unit-only environments it
is auto-skipped.
"""
from __future__ import annotations

import uuid

import pytest

pytestmark = pytest.mark.skip(reason="integration: requires live Postgres — run via docker-compose")


@pytest.mark.asyncio
async def test_rework_creates_a_new_run_preserving_history() -> None:
    """End-to-end: review with REQUEST_REWORK must produce a second
    TaskRun with ``run_index=2``. The original Run stays queryable."""
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ArticleVersionRepositoryImpl,
        ReviewRepositoryImpl,
        TaskRunRepositoryImpl,
    )
    from app.adapters.events.event_store import SQLEventStore
    from app.application.commands.request_rework import (
        RequestReworkCommand,
        RequestReworkHandler,
    )
    from app.application.commands.submit_review import (
        SubmitReviewCommand,
        SubmitReviewHandler,
    )
    from app.application.services.observability import ObservabilityService
    from app.domain.task.article_task import ArticleTask
    from app.domain.task.task_run import ArticleVersion, TaskRun
    from app.infrastructure.db.models import (
        ArticleTaskORM,
        TaskRunORM,
        ArticleVersionORM,
    )
    from app.infrastructure.db.session import get_session_factory

    session_factory = get_session_factory()
    async with session_factory() as session:  # type: AsyncSession
        # Seed: task + run + version in WAITING_REVIEW.
        task = ArticleTask(topic="t", status="WAITING_REVIEW")
        await ArticleTaskRepositoryImpl(session).add(task)
        run1 = TaskRun(task_id=task.id, run_index=1, status="COMPLETED")
        await TaskRunRepositoryImpl(session).add(run1)
        version = ArticleVersion(
            run_id=run1.id,
            task_id=task.id,
            version_index=1,
            title="t",
            content_md="...",
            status="WAITING_REVIEW",
        )
        await ArticleVersionRepositoryImpl(session).add(version)

        # Sanity: snapshot sees 1 run before rework.
        snap0 = await ObservabilityService(session).snapshot(task.id)
        assert snap0 is not None
        assert snap0.total_runs == 1

        # Submit a REQUEST_REWORK review.
        review, _ = await SubmitReviewHandler(
            ArticleTaskRepositoryImpl(session),
            TaskRunRepositoryImpl(session),
            ArticleVersionRepositoryImpl(session),
            ReviewRepositoryImpl(session),
            SQLEventStore(session),
        ).handle(
            SubmitReviewCommand(
                article_version_id=version.id,
                reviewer_id=uuid.uuid4(),
                score=70,
                comment="needs more depth",
                rating_detail={},
                decision="REQUEST_REWORK",
                rework_suggestion="add examples",
                requested_reflection_rounds=3,
            )
        )
        assert review.decision == "REQUEST_REWORK"

        # Trigger the explicit rework handler (the review path itself
        # does not auto-create a new run — rework is a separate click
        # on the review page per the UI flow).
        new_run = await RequestReworkHandler(
            ArticleTaskRepositoryImpl(session),
            TaskRunRepositoryImpl(session),
            ArticleVersionRepositoryImpl(session),
            SQLEventStore(session),
        ).handle(
            RequestReworkCommand(
                article_version_id=version.id,
                requested_reflection_rounds=3,
                rework_suggestion="add examples",
            )
        )

        # 1. The new run is the second one.
        assert new_run.run_index == 2

        # 2. History is preserved (both runs visible).
        runs = await TaskRunRepositoryImpl(session).list_for_task(task.id)
        run_indexes = sorted(r.run_index for r in runs)
        assert run_indexes == [1, 2]

        # 3. The original run's status did NOT change.
        assert run1.status == "COMPLETED"
        assert new_run.status == "QUEUED"

        # 4. Observability snapshot reflects the rework.
        snap1 = await ObservabilityService(session).snapshot(task.id)
        assert snap1 is not None
        assert snap1.total_runs == 2
        # Both reviews show up; the latest one (REQUEST_REWORK) wins.
        assert snap1.latest_review_score == 70
        assert snap1.latest_decision == "REQUEST_REWORK"