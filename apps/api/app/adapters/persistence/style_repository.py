"""Style persistence adapter (SQLModel).

Implements `StyleRepository` port using SQLAlchemy async session. Methods that
mutate state call `flush()` only — the surrounding `get_session()` dependency
is responsible for `commit()`/`rollback()`.

Design (revised 2026-07): a style is a single mutable row (`writing_styles`).
There is no version chain and no optimization-proposal table — both were
removed when the style model collapsed to one source of truth. `description`
edits flow through `update_style` and take effect for every referencing task.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.style.style import WritingStyle
from app.infrastructure.db.models import WritingStyleORM


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class StyleRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # =================================================================
    # Writes
    # =================================================================

    async def add_style(self, style: WritingStyle) -> None:
        orm = WritingStyleORM(
            id=style.id,
            name=style.name,
            description=style.description,
            owner_id=style.owner_id,
            created_at=style.created_at,
            updated_at=style.updated_at,
        )
        self._session.add(orm)
        await self._session.flush()

    async def update_style(self, style: WritingStyle) -> None:
        row = (
            await self._session.execute(
                select(WritingStyleORM).where(WritingStyleORM.id == style.id)
            )
        ).scalar_one()
        row.name = style.name
        row.description = style.description
        # Bump updated_at so list ordering reflects the most recent change.
        row.updated_at = _utc_now()
        await self._session.flush()

    async def delete_style(self, style_id: uuid.UUID) -> None:
        await self._session.execute(
            delete(WritingStyleORM).where(WritingStyleORM.id == style_id)
        )
        await self._session.flush()

    # =================================================================
    # Reads
    # =================================================================

    async def get_style(self, style_id: uuid.UUID) -> WritingStyle | None:
        row = (
            await self._session.execute(
                select(WritingStyleORM).where(WritingStyleORM.id == style_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return self._hydrate_style(row)

    async def list_styles(
        self,
        *,
        keyword: str | None = None,
        owner_id: uuid.UUID | None = None,
        sort_by: str = "updated_at",
        order: str = "desc",
        limit: int = 100,
        offset: int = 0,
    ) -> list[WritingStyle]:
        stmt = select(WritingStyleORM)

        if keyword:
            like = f"%{keyword}%"
            stmt = stmt.where(
                or_(
                    WritingStyleORM.name.ilike(like),
                    WritingStyleORM.description.ilike(like),
                )
            )
        if owner_id is not None:
            stmt = stmt.where(WritingStyleORM.owner_id == owner_id)

        sort_col = {
            "updated_at": WritingStyleORM.updated_at,
            "created_at": WritingStyleORM.created_at,
            "name": WritingStyleORM.name,
        }.get(sort_by, WritingStyleORM.updated_at)
        stmt = stmt.order_by(sort_col.desc() if order == "desc" else sort_col.asc())
        stmt = stmt.limit(limit).offset(offset)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._hydrate_style(r) for r in rows]

    async def count_styles(
        self,
        *,
        keyword: str | None = None,
        owner_id: uuid.UUID | None = None,
    ) -> int:
        stmt = select(func.count(WritingStyleORM.id))
        if keyword:
            like = f"%{keyword}%"
            stmt = stmt.where(
                or_(
                    WritingStyleORM.name.ilike(like),
                    WritingStyleORM.description.ilike(like),
                )
            )
        if owner_id is not None:
            stmt = stmt.where(WritingStyleORM.owner_id == owner_id)
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def count_tasks_referencing_style(self, style_id: uuid.UUID) -> int:
        """Count article tasks that reference this style.

        DeleteStyle refuses to drop a style while any task references it
        (FK from `article_tasks.style_id`). Returning a count lets the
        command raise ConflictError with an actionable message.
        """
        from app.infrastructure.db.models import ArticleTaskORM

        stmt = select(func.count(ArticleTaskORM.id)).where(
            ArticleTaskORM.style_id == style_id
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    # =================================================================
    # Hydration helpers
    # =================================================================

    @staticmethod
    def _hydrate_style(row: WritingStyleORM) -> WritingStyle:
        return WritingStyle(
            id=row.id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            name=row.name,
            description=row.description or "",
            owner_id=row.owner_id,
        )
