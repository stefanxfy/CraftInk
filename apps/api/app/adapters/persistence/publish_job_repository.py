"""PublishJob persistence adapter. 仿 ``web_search_repository.py``."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.publishing.publish_job import PublishJob
from app.infrastructure.db.models import PublishJobORM


class PublishJobRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, job_id: uuid.UUID) -> PublishJob | None:
        row = (
            await self._session.execute(
                select(PublishJobORM).where(PublishJobORM.id == job_id)
            )
        ).scalar_one_or_none()
        return self._from_orm(row) if row else None

    async def add(self, job: PublishJob) -> None:
        self._session.add(self._to_orm(job))
        await self._session.flush()

    async def update(self, job: PublishJob) -> None:
        row = (
            await self._session.execute(
                select(PublishJobORM).where(PublishJobORM.id == job.id)
            )
        ).scalar_one()
        # 顶层字段
        row.article_version_id = job.article_version_id
        row.task_id = job.task_id
        row.platform = job.platform
        row.theme_id = job.theme_id
        row.status = job.status
        row.prepared_markdown = job.prepared_markdown
        row.preview_html = job.preview_html
        row.beautify_annotations = job.beautify_annotations
        row.cover_src = job.cover_src
        row.media_id = job.media_id
        row.error_code = job.error_code
        row.error_message = job.error_message
        row.celery_task_id = job.celery_task_id
        row.started_at = job.started_at
        row.finished_at = job.finished_at
        # preprocess 子阶段
        row.preprocess_status = job.preprocess_status
        row.preprocess_started_at = job.preprocess_started_at
        row.preprocess_finished_at = job.preprocess_finished_at
        row.preprocess_images_count = job.preprocess_images_count
        row.preprocess_images_failed = job.preprocess_images_failed
        row.preprocess_errors = list(job.preprocess_errors)
        row.preprocess_output_dir = job.preprocess_output_dir
        row.preprocess_error_code = job.preprocess_error_code
        row.preprocess_error_message = job.preprocess_error_message
        # render 子阶段
        row.render_status = job.render_status
        row.render_started_at = job.render_started_at
        row.render_finished_at = job.render_finished_at
        row.render_error_code = job.render_error_code
        row.render_error_message = job.render_error_message
        # publish 子阶段
        row.publish_status = job.publish_status
        row.publish_started_at = job.publish_started_at
        row.publish_finished_at = job.publish_finished_at
        row.publish_error_code = job.publish_error_code
        row.publish_error_message = job.publish_error_message
        await self._session.flush()

    async def latest_for_version(self, version_id: uuid.UUID) -> PublishJob | None:
        stmt = (
            select(PublishJobORM)
            .where(PublishJobORM.article_version_id == version_id)
            .order_by(PublishJobORM.created_at.desc())
        )
        row = (await self._session.execute(stmt)).scalars().first()
        return self._from_orm(row) if row else None

    async def list_for_version(self, version_id: uuid.UUID) -> list[PublishJob]:
        stmt = (
            select(PublishJobORM)
            .where(PublishJobORM.article_version_id == version_id)
            .order_by(PublishJobORM.created_at.desc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._from_orm(r) for r in rows]

    @staticmethod
    def _to_orm(j: PublishJob) -> PublishJobORM:
        return PublishJobORM(
            id=j.id,
            article_version_id=j.article_version_id,
            task_id=j.task_id,
            platform=j.platform,
            theme_id=j.theme_id,
            status=j.status,
            prepared_markdown=j.prepared_markdown,
            preview_html=j.preview_html,
            beautify_annotations=j.beautify_annotations,
            cover_src=j.cover_src,
            media_id=j.media_id,
            error_code=j.error_code,
            error_message=j.error_message,
            celery_task_id=j.celery_task_id,
            started_at=j.started_at,
            finished_at=j.finished_at,
            preprocess_status=j.preprocess_status,
            preprocess_started_at=j.preprocess_started_at,
            preprocess_finished_at=j.preprocess_finished_at,
            preprocess_images_count=j.preprocess_images_count,
            preprocess_images_failed=j.preprocess_images_failed,
            preprocess_errors=list(j.preprocess_errors),
            preprocess_output_dir=j.preprocess_output_dir,
            preprocess_error_code=j.preprocess_error_code,
            preprocess_error_message=j.preprocess_error_message,
            render_status=j.render_status,
            render_started_at=j.render_started_at,
            render_finished_at=j.render_finished_at,
            render_error_code=j.render_error_code,
            render_error_message=j.render_error_message,
            publish_status=j.publish_status,
            publish_started_at=j.publish_started_at,
            publish_finished_at=j.publish_finished_at,
            publish_error_code=j.publish_error_code,
            publish_error_message=j.publish_error_message,
        )

    @staticmethod
    def _from_orm(row: PublishJobORM) -> PublishJob:
        return PublishJob(
            id=row.id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            article_version_id=row.article_version_id,
            task_id=row.task_id,
            platform=row.platform,
            theme_id=row.theme_id,
            status=row.status,
            prepared_markdown=row.prepared_markdown,
            preview_html=row.preview_html,
            beautify_annotations=row.beautify_annotations,
            cover_src=row.cover_src,
            media_id=row.media_id,
            error_code=row.error_code,
            error_message=row.error_message,
            celery_task_id=row.celery_task_id,
            started_at=row.started_at,
            finished_at=row.finished_at,
            preprocess_status=row.preprocess_status,
            preprocess_started_at=row.preprocess_started_at,
            preprocess_finished_at=row.preprocess_finished_at,
            preprocess_images_count=row.preprocess_images_count or 0,
            preprocess_images_failed=row.preprocess_images_failed or 0,
            preprocess_errors=list(row.preprocess_errors or []),
            preprocess_output_dir=row.preprocess_output_dir,
            preprocess_error_code=row.preprocess_error_code,
            preprocess_error_message=row.preprocess_error_message,
            render_status=row.render_status,
            render_started_at=row.render_started_at,
            render_finished_at=row.render_finished_at,
            render_error_code=row.render_error_code,
            render_error_message=row.render_error_message,
            publish_status=row.publish_status,
            publish_started_at=row.publish_started_at,
            publish_finished_at=row.publish_finished_at,
            publish_error_code=row.publish_error_code,
            publish_error_message=row.publish_error_message,
        )