"""Task / Run / Version / Review persistence adapters."""
from __future__ import annotations

import uuid
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import ArticleVersion, TaskRun
from app.domain.task.review import Review

from app.adapters.persistence._mapping import (
    reflection_from_orm,
    review_from_orm,
    run_from_orm,
    stage_from_orm,
    task_from_orm,
    version_from_orm,
)
from app.infrastructure.db.models import (
    ArticleTaskORM,
    ReviewORM,
    TaskRunORM,
    ArticleVersionORM,
)


class ArticleTaskRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, task: ArticleTask) -> None:
        orm = ArticleTaskORM(
            id=task.id,
            topic=task.topic,
            status=task.status,
            max_reflection_rounds=task.max_reflection_rounds,
            web_search_enabled=task.web_search_enabled,
            use_knowledge_base=task.use_knowledge_base,
            selected_material_ids=[str(x) for x in task.selected_material_ids],
            style_version_id=task.style_version_id,
            llm_provider_config_id=task.llm_provider_config_id,
            score_threshold_pass=task.score_threshold_pass,
            paragraph_mode=task.paragraph_mode,
            writing_guidance=task.writing_guidance or None,
            created_by=task.created_by,
        )
        self._session.add(orm)
        await self._session.flush()

    async def get(self, task_id: uuid.UUID) -> ArticleTask | None:
        result = await self._session.execute(
            select(ArticleTaskORM).where(ArticleTaskORM.id == task_id)
        )
        row = result.scalar_one_or_none()
        return task_from_orm(row) if row else None

    async def update(self, task: ArticleTask) -> None:
        result = await self._session.execute(
            select(ArticleTaskORM).where(ArticleTaskORM.id == task.id)
        )
        orm = result.scalar_one()
        orm.topic = task.topic
        orm.status = task.status
        orm.max_reflection_rounds = task.max_reflection_rounds
        orm.web_search_enabled = task.web_search_enabled
        orm.use_knowledge_base = task.use_knowledge_base
        orm.selected_material_ids = [str(x) for x in task.selected_material_ids]
        # llm_provider_config_id MUST be persisted here — rework switches the
        # provider by writing task.llm_provider_config_id; without this line the
        # update was silently dropped and the worker kept using the old provider.
        orm.llm_provider_config_id = task.llm_provider_config_id
        orm.score_threshold_pass = task.score_threshold_pass
        orm.paragraph_mode = task.paragraph_mode
        orm.writing_guidance = task.writing_guidance or None
        await self._session.flush()

    async def list_by_status(
        self, status: str, limit: int = 50, offset: int = 0
    ) -> list[ArticleTask]:
        stmt = select(ArticleTaskORM).order_by(ArticleTaskORM.updated_at.desc()).limit(limit).offset(offset)
        if status:
            stmt = stmt.where(ArticleTaskORM.status == status)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [task_from_orm(r) for r in rows]

    async def delete(self, task_id: uuid.UUID) -> bool:
        """Hard-delete a task and every dependent row (cascade).

        The ORM models intentionally do **not** declare ``ondelete=CASCADE``
        on the ``task_id`` / ``run_id`` foreign keys — we keep cascade
        explicit so the audit trail stays in the application layer and we
        can unit-test each leg. Delete order is reverse-dependency to
        keep every FK violation impossible:

            paragraphs → reviews
                              → reflection_rounds
                              → usage_metrics
                              → article_versions
                              → task_runs
                              → task_events
                              → article_tasks

        Returns ``True`` when a row was deleted, ``False`` when the task
        didn't exist (caller can map to 404). A 0-row cascade is a
        legitimate outcome (e.g. a FAILED task that never produced a
        run), so we don't differentiate "deleted nothing else" from
        "deleted the task only" — both are success.
        """
        from sqlalchemy import delete as _delete
        from app.infrastructure.db.models import (
            ArticleVersionORM,
            ArticleTaskORM,
            ParagraphORM,
            ReflectionRoundORM,
            ReviewORM,
            TaskEventORM,
            TaskRunORM,
            TaskRunStageORM,
            UsageMetricORM,
        )

        # Resolve the row (and existence) once up front — saves us from
        # chasing the task through task_runs just to discover the id was
        # wrong. Lock isn't needed: the handler already raised 409 if a
        # concurrent transition snuck the task out of a deletable state.
        result = await self._session.execute(
            select(ArticleTaskORM.id).where(ArticleTaskORM.id == task_id)
        )
        if result.scalar_one_or_none() is None:
            return False

        # Collect the run ids this task owns so we can scope runs/usage/
        # reflections/reviews to exactly what belongs here.
        run_rows = await self._session.execute(
            select(TaskRunORM.id).where(TaskRunORM.task_id == task_id)
        )
        run_ids = [r for r in run_rows.scalars().all()]

        version_ids: list[uuid.UUID] = []
        if run_ids:
            v_rows = await self._session.execute(
                select(ArticleVersionORM.id).where(ArticleVersionORM.task_id == task_id)
            )
            version_ids = [v for v in v_rows.scalars().all()]

        # ---- 1. leaf rows that reference paragraphs / versions / runs ----
        if version_ids:
            await self._session.execute(
                _delete(ParagraphORM).where(ParagraphORM.article_version_id.in_(version_ids))
            )
            await self._session.execute(
                _delete(ReviewORM).where(ReviewORM.article_version_id.in_(version_ids))
            )
            await self._session.execute(
                _delete(ArticleVersionORM).where(ArticleVersionORM.task_id == task_id)
            )

        if run_ids:
            await self._session.execute(
                _delete(ReflectionRoundORM).where(ReflectionRoundORM.run_id.in_(run_ids))
            )
            await self._session.execute(
                _delete(TaskRunStageORM).where(TaskRunStageORM.run_id.in_(run_ids))
            )
            await self._session.execute(
                _delete(UsageMetricORM).where(UsageMetricORM.run_id.in_(run_ids))
            )
            await self._session.execute(
                _delete(TaskRunORM).where(TaskRunORM.task_id == task_id)
            )

        # ---- 2. task-scoped rows (independent of run/version subsets) ----
        await self._session.execute(
            _delete(TaskEventORM).where(TaskEventORM.task_id == task_id)
        )

        # ---- 3. the task itself last (parent) ----
        await self._session.execute(_delete(ArticleTaskORM).where(ArticleTaskORM.id == task_id))

        await self._session.flush()
        return True
        stmt = select(ArticleTaskORM).order_by(ArticleTaskORM.updated_at.desc()).limit(limit).offset(offset)
        if status:
            stmt = stmt.where(ArticleTaskORM.status == status)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [task_from_orm(r) for r in rows]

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
        """US4 / T095: real DB-side filter + sort + paginate.

        ``sort`` is already whitelisted by the handler; we duplicate the
        check as defence-in-depth so an unvalidated string never reaches
        the ORDER BY clause. Rows are ordered by ``sort order`` then
        ``id asc`` to keep pagination stable when many rows share the
        same sort key (e.g. tasks updated in the same second).
        """
        from app.application.queries.list_tasks import SORT_WHITELIST, ORDER_WHITELIST
        from app.domain.shared.errors import ValidationError

        if sort not in SORT_WHITELIST:
            raise ValidationError(
                f"sort must be one of {sorted(SORT_WHITELIST)}",
                details={"field": "sort", "value": sort},
            )
        if order not in ORDER_WHITELIST:
            raise ValidationError(
                f"order must be one of {sorted(ORDER_WHITELIST)}",
                details={"field": "order", "value": order},
            )

        stmt = select(ArticleTaskORM)
        if statuses:
            # IN (...) works identically on PostgreSQL and SQLite for
            # string lists; the `status` column has a BTree index.
            stmt = stmt.where(ArticleTaskORM.status.in_(statuses))
        if keyword:
            stmt = stmt.where(ArticleTaskORM.topic.ilike(f"%{keyword}%"))

        # Order by a column expression rather than raw SQL — SQLAlchemy's
        # compiler handles Attribute access safely across dialects.
        sort_col = getattr(ArticleTaskORM, sort)
        order_fn = sort_col.asc if order == "asc" else sort_col.desc
        stmt = stmt.order_by(order_fn(), ArticleTaskORM.id.asc())
        stmt = stmt.limit(limit).offset(offset)

        rows = (await self._session.execute(stmt)).scalars().all()
        return [task_from_orm(r) for r in rows]

    async def count(
        self,
        *,
        statuses: list[str] | None,
        keyword: str | None,
    ) -> int:
        from sqlalchemy import func as _func

        stmt = select(_func.count()).select_from(ArticleTaskORM)
        if statuses:
            stmt = stmt.where(ArticleTaskORM.status.in_(statuses))
        if keyword:
            stmt = stmt.where(ArticleTaskORM.topic.ilike(f"%{keyword}%"))
        result = await self._session.execute(stmt)
        return int(result.scalar_one())


class TaskRunRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, run: TaskRun) -> None:
        orm = TaskRunORM(
            id=run.id,
            task_id=run.task_id,
            run_index=run.run_index,
            status=run.status,
            started_at=run.started_at,
            finished_at=run.finished_at,
            error_code=run.error_code,
            error_message=run.error_message,
            celery_task_id=run.celery_task_id,
        )
        self._session.add(orm)
        await self._session.flush()

    async def get(self, run_id: uuid.UUID) -> TaskRun | None:
        row = (
            await self._session.execute(select(TaskRunORM).where(TaskRunORM.id == run_id))
        ).scalar_one_or_none()
        return run_from_orm(row) if row else None

    async def latest_for_task(self, task_id: uuid.UUID) -> TaskRun | None:
        stmt = (
            select(TaskRunORM)
            .where(TaskRunORM.task_id == task_id)
            .order_by(TaskRunORM.run_index.desc())
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return run_from_orm(row) if row else None

    async def list_for_task(self, task_id: uuid.UUID) -> list[TaskRun]:
        stmt = (
            select(TaskRunORM)
            .where(TaskRunORM.task_id == task_id)
            .order_by(TaskRunORM.run_index.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [run_from_orm(r) for r in rows]

    async def update(self, run: TaskRun) -> None:
        row = (
            await self._session.execute(select(TaskRunORM).where(TaskRunORM.id == run.id))
        ).scalar_one()
        row.status = run.status
        row.started_at = run.started_at
        row.finished_at = run.finished_at
        row.error_code = run.error_code
        row.error_message = run.error_message
        row.celery_task_id = run.celery_task_id
        await self._session.flush()


class ArticleVersionRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, version: ArticleVersion) -> None:
        orm = ArticleVersionORM(
            id=version.id,
            run_id=version.run_id,
            task_id=version.task_id,
            version_index=version.version_index,
            title=version.title,
            status=version.status,
            snapshot_diff_summary=version.snapshot_diff_summary,
        )
        self._session.add(orm)
        await self._session.flush()

    async def get(self, version_id: uuid.UUID) -> ArticleVersion | None:
        row = (
            await self._session.execute(
                select(ArticleVersionORM).where(ArticleVersionORM.id == version_id)
            )
        ).scalar_one_or_none()
        return version_from_orm(row) if row else None

    async def latest_for_run(self, run_id: uuid.UUID) -> ArticleVersion | None:
        stmt = (
            select(ArticleVersionORM)
            .where(ArticleVersionORM.run_id == run_id)
            .order_by(ArticleVersionORM.version_index.desc())
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return version_from_orm(row) if row else None

    async def latest_for_task(self, task_id: uuid.UUID) -> ArticleVersion | None:
        """Latest article version across ALL runs of a task (highest
        ``version_index``). ``version_index`` is task-wide monotonic (see
        ``_persist._next_version_index``), so this always returns the most
        recent version that actually has content. Unlike
        ``latest_for_run``, this does NOT return None during a rework window
        where the newest run has yet to produce a draft — so the detail page's
        "最新正文" card keeps showing the previous version's body while a
        rework run is in flight, instead of going blank.
        """
        stmt = (
            select(ArticleVersionORM)
            .where(ArticleVersionORM.task_id == task_id)
            .order_by(ArticleVersionORM.version_index.desc())
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return version_from_orm(row) if row else None

    async def list_for_task(self, task_id: uuid.UUID) -> list[ArticleVersion]:
        stmt = (
            select(ArticleVersionORM)
            .where(ArticleVersionORM.task_id == task_id)
            .order_by(ArticleVersionORM.created_at.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [version_from_orm(r) for r in rows]

    async def update(self, version: ArticleVersion) -> None:
        row = (
            await self._session.execute(
                select(ArticleVersionORM).where(ArticleVersionORM.id == version.id)
            )
        ).scalar_one()
        row.status = version.status
        row.title = version.title
        row.snapshot_diff_summary = version.snapshot_diff_summary
        await self._session.flush()


class ReviewRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, review: Review) -> None:
        orm = ReviewORM(
            id=review.id,
            article_version_id=review.article_version_id,
            reviewer_id=review.reviewer_id,
            score=review.score,
            comment=review.comment,
            rating_detail=review.rating_detail,
            decision=review.decision,
            rework_suggestion=review.rework_suggestion,
            requested_reflection_rounds=review.requested_reflection_rounds,
        )
        self._session.add(orm)
        await self._session.flush()

    async def list_for_version(self, version_id: uuid.UUID) -> list[Review]:
        stmt = (
            select(ReviewORM)
            .where(ReviewORM.article_version_id == version_id)
            .order_by(ReviewORM.created_at.desc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [review_from_orm(r) for r in rows]

    async def list_for_writer(self, reviewer_id: uuid.UUID) -> list[Review]:
        stmt = (
            select(ReviewORM)
            .where(ReviewORM.reviewer_id == reviewer_id)
            .order_by(ReviewORM.created_at.desc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [review_from_orm(r) for r in rows]

    async def latest_for_task(self, task_id: uuid.UUID) -> Review | None:
        """Most recent review across all of a task's versions (created_at desc).

        Used by draft_only to surface the rework suggestion from the review
        that triggered this rework run, so the drafter/rewriter is guided by it.
        """
        stmt = (
            select(ReviewORM)
            .join(ArticleVersionORM, ArticleVersionORM.id == ReviewORM.article_version_id)
            .where(ArticleVersionORM.task_id == task_id)
            .order_by(ReviewORM.created_at.desc())
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return review_from_orm(row) if row else None

    async def list_for_task(self, task_id: uuid.UUID) -> list[Review]:
        """All reviews across a task's versions, oldest-first (timeline order).

        Used by draft_only to aggregate task-level long-term memory (历次
        用户纠正). Ascending so the memory reads as a chronological thread;
        the caller dedupes + applies the recency-weighted truncation.
        """
        stmt = (
            select(ReviewORM)
            .join(ArticleVersionORM, ArticleVersionORM.id == ReviewORM.article_version_id)
            .where(ArticleVersionORM.task_id == task_id)
            .order_by(ReviewORM.created_at.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [review_from_orm(r) for r in rows]


class ReflectionRoundRepositoryImpl:
    """SQLAlchemy-backed ``ReflectionRoundRepository`` (US5 / FR-013).

    Backed by ``reflection_rounds``. Rounds belong to a ``TaskRun`` (1:N)
    and optionally point at the ``ArticleVersion`` they reflected on —
    nullable because a round may be about the current draft before the
    rewrite produces a new version.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, round) -> None:
        from app.domain.task.reflection import ReflectionRound as _RR  # noqa: F401
        from app.infrastructure.db.models import ReflectionRoundORM

        orm = ReflectionRoundORM(
            id=round.id,
            run_id=round.run_id,
            round_index=round.round_index,
            article_version_id=round.article_version_id,
            issues=list(round.issues or []),
            suggestions=list(round.suggestions or []),
            rewrite_summary=round.rewrite_summary or None,
            ai_score=round.ai_score,
            needs_optimization=round.needs_optimization,
            reflection_summary=round.reflection_summary or None,
        )
        self._session.add(orm)
        await self._session.flush()

    async def get(self, round_id: uuid.UUID):
        from app.infrastructure.db.models import ReflectionRoundORM

        row = (
            await self._session.execute(
                select(ReflectionRoundORM).where(ReflectionRoundORM.id == round_id)
            )
        ).scalar_one_or_none()
        return reflection_from_orm(row) if row else None

    async def list_for_run(self, run_id: uuid.UUID) -> list:
        from app.infrastructure.db.models import ReflectionRoundORM

        stmt = (
            select(ReflectionRoundORM)
            .where(ReflectionRoundORM.run_id == run_id)
            .order_by(ReflectionRoundORM.round_index.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [reflection_from_orm(r) for r in rows]

    async def list_for_version(self, version_id: uuid.UUID) -> list:
        from app.infrastructure.db.models import ReflectionRoundORM

        stmt = (
            select(ReflectionRoundORM)
            .where(ReflectionRoundORM.article_version_id == version_id)
            .order_by(ReflectionRoundORM.round_index.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [reflection_from_orm(r) for r in rows]

    async def latest_for_run(self, run_id: uuid.UUID):
        from app.infrastructure.db.models import ReflectionRoundORM

        stmt = (
            select(ReflectionRoundORM)
            .where(ReflectionRoundORM.run_id == run_id)
            .order_by(ReflectionRoundORM.round_index.desc())
            .limit(1)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return reflection_from_orm(row) if row else None

    async def list_for_task(self, task_id: uuid.UUID) -> list:
        """All reflection rounds across a task's runs, oldest-first.

        Used by draft_only to aggregate task-level long-term memory (历次
        AI 反思 issues/suggestions). Joined through TaskRunORM because rounds
        belong to runs, not tasks directly.
        """
        from app.infrastructure.db.models import ReflectionRoundORM, TaskRunORM

        stmt = (
            select(ReflectionRoundORM)
            .join(TaskRunORM, TaskRunORM.id == ReflectionRoundORM.run_id)
            .where(TaskRunORM.task_id == task_id)
            .order_by(ReflectionRoundORM.created_at.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [reflection_from_orm(r) for r in rows]


class TaskRunStageRepositoryImpl:
    """SQLAlchemy-backed ``TaskRunStageRepository``.

    Mirrors ``ReflectionRoundRepositoryImpl``: flush-only transaction
    discipline (commit is the outer graph wrapper's job) and lazy ORM
    import to avoid circulars. ``list_for_run`` orders by ``created_at``
    asc so the UI timeline reflects execution order (draft → reflect_n →
    rewrite_n → review); reflect/rewrite of the same round share a
    ``round_index`` but differ in wall-clock order.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, stage) -> None:
        from app.infrastructure.db.models import TaskRunStageORM

        orm = TaskRunStageORM(
            id=stage.id,
            run_id=stage.run_id,
            task_id=stage.task_id,
            stage_key=stage.stage_key,
            stage_type=stage.stage_type,
            status=stage.status,
            round_index=stage.round_index,
            reasoning_content=stage.reasoning_content,
            result_summary=dict(stage.result_summary or {}),
            article_version_id=stage.article_version_id,
            reflection_round_id=stage.reflection_round_id,
            started_at=stage.started_at,
            finished_at=stage.finished_at,
            elapsed_ms=stage.elapsed_ms,
            prompt_tokens=stage.prompt_tokens,
            completion_tokens=stage.completion_tokens,
            total_tokens=stage.total_tokens,
            cached_tokens=stage.cached_tokens,
        )
        self._session.add(orm)
        await self._session.flush()

    async def get(self, stage_id: uuid.UUID):
        from app.infrastructure.db.models import TaskRunStageORM

        row = (
            await self._session.execute(
                select(TaskRunStageORM).where(TaskRunStageORM.id == stage_id)
            )
        ).scalar_one_or_none()
        return stage_from_orm(row) if row else None

    async def get_by_key(self, run_id: uuid.UUID, stage_key: str):
        from app.infrastructure.db.models import TaskRunStageORM

        row = (
            await self._session.execute(
                select(TaskRunStageORM).where(
                    TaskRunStageORM.run_id == run_id,
                    TaskRunStageORM.stage_key == stage_key,
                )
            )
        ).scalar_one_or_none()
        return stage_from_orm(row) if row else None

    async def list_for_run(self, run_id: uuid.UUID) -> list:
        from app.infrastructure.db.models import TaskRunStageORM

        stmt = (
            select(TaskRunStageORM)
            .where(TaskRunStageORM.run_id == run_id)
            .order_by(TaskRunStageORM.created_at.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [stage_from_orm(r) for r in rows]

    async def update(self, stage) -> None:
        from app.infrastructure.db.models import TaskRunStageORM

        row = (
            await self._session.execute(
                select(TaskRunStageORM).where(TaskRunStageORM.id == stage.id)
            )
        ).scalar_one()
        row.status = stage.status
        row.round_index = stage.round_index
        row.reasoning_content = stage.reasoning_content
        row.result_summary = dict(stage.result_summary or {})
        row.article_version_id = stage.article_version_id
        row.reflection_round_id = stage.reflection_round_id
        row.started_at = stage.started_at
        row.finished_at = stage.finished_at
        row.elapsed_ms = stage.elapsed_ms
        row.prompt_tokens = stage.prompt_tokens
        row.completion_tokens = stage.completion_tokens
        row.total_tokens = stage.total_tokens
        row.cached_tokens = stage.cached_tokens
        await self._session.flush()
