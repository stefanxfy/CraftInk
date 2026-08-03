"""Image style persistence adapter (migration 0024)."""
from __future__ import annotations

import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.imaging.image_style import ImageStyle
from app.infrastructure.db.models import ImageStyleORM


class ImageStyleRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, style_id: uuid.UUID) -> ImageStyle | None:
        row = (
            await self._session.execute(
                select(ImageStyleORM).where(ImageStyleORM.id == style_id)
            )
        ).scalar_one_or_none()
        return self._from_orm(row) if row else None

    async def list(
        self, *, only_active: bool = False, purpose: str | None = None
    ) -> list[ImageStyle]:
        stmt = select(ImageStyleORM).order_by(ImageStyleORM.created_at.asc())
        if only_active:
            stmt = stmt.where(ImageStyleORM.is_active.is_(True))
        if purpose:
            stmt = stmt.where(ImageStyleORM.purpose == purpose)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._from_orm(r) for r in rows]

    async def add(self, style: ImageStyle) -> None:
        orm = ImageStyleORM(
            id=style.id,
            name=style.name,
            purpose=style.purpose,
            prompt=style.prompt,
            aspect_ratio=style.aspect_ratio,
            is_active=style.is_active,
        )
        self._session.add(orm)
        await self._session.flush()

    async def update(self, style: ImageStyle) -> None:
        row = (
            await self._session.execute(
                select(ImageStyleORM).where(ImageStyleORM.id == style.id)
            )
        ).scalar_one()
        row.name = style.name
        row.purpose = style.purpose
        row.prompt = style.prompt
        row.aspect_ratio = style.aspect_ratio
        row.is_active = style.is_active
        await self._session.flush()

    async def delete(self, style_id: uuid.UUID) -> None:
        await self._session.execute(
            delete(ImageStyleORM).where(ImageStyleORM.id == style_id)
        )

    @staticmethod
    def _from_orm(row: ImageStyleORM) -> ImageStyle:
        return ImageStyle(
            id=row.id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            name=row.name,
            purpose=row.purpose,
            prompt=row.prompt,
            aspect_ratio=row.aspect_ratio,
            is_active=row.is_active,
        )
