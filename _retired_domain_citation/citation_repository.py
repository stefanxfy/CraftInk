"""Paragraph persistence adapter.

Historically also held ``CitationRepositoryImpl`` (FR-011 paragraph↔chunk
linkage), removed when citation tracking was deleted. Only
``ParagraphRepositoryImpl`` remains; the file name ``citation_repository`` is
retained to avoid a sweeping import rename across routes / graph / tests.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.article.paragraph import Paragraph
from app.infrastructure.db.models import ParagraphORM


class ParagraphRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, paragraph: Paragraph) -> None:
        orm = ParagraphORM(
            id=paragraph.id,
            article_version_id=paragraph.article_version_id,
            paragraph_id=paragraph.paragraph_id,
            ordinal=paragraph.ordinal,
            content_md=paragraph.content_md,
        )
        self._session.add(orm)
        await self._session.flush()

    async def list_for_version(self, version_id: uuid.UUID) -> list[Paragraph]:
        stmt = (
            select(ParagraphORM)
            .where(ParagraphORM.article_version_id == version_id)
            .order_by(ParagraphORM.ordinal.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            Paragraph(
                id=r.id,
                article_version_id=r.article_version_id,
                paragraph_id=r.paragraph_id,
                ordinal=r.ordinal,
                content_md=r.content_md,
            )
            for r in rows
        ]
