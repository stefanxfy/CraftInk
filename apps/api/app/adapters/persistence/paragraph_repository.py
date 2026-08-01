"""Paragraph persistence adapter."""
from __future__ import annotations

import uuid

from sqlalchemy import delete, select, update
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

    async def update_content(self, paragraph_id: uuid.UUID, content_md: str) -> None:
        """原地更新单段 content_md。paragraph_id 锚点保持不变。"""
        await self._session.execute(
            update(ParagraphORM)
            .where(ParagraphORM.id == paragraph_id)
            .values(content_md=content_md)
        )
        await self._session.flush()

    async def replace_all_for_version(
        self, version_id: uuid.UUID, new_paragraphs: list[Paragraph]
    ) -> list[Paragraph]:
        """整版本替换段落(人工编辑正文路径)。

        实现策略「先删后插 + ordinal 占位再校正」:
        1. DELETE 旧 rows(同一事务,FK 级联影响为零——paragraphs 没有反向 FK)。
        2. INSERT 新 rows,ordinal 用 -(index+1) 占位,确保与新 rows 自身不撞唯一;
           也无需顾虑「同一事务内已 delete」——delete 立即生效。
        3. UPDATE 把 ordinal 校正为正数 1..N(此时表内只有新 rows,无撞唯一风险)。
        4. flush + 回读新 rows(按 ordinal ASC 排序)。

        选「占位 + 校正」而非「排序后逐行 update」是为了:即便 new_paragraphs 传入
        的 ordinal 顺序与列表顺序不一致(上游拼错),最终落库的 ordinal 一定
        1..N 严格递增,反映用户在 textarea 中的编辑顺序。

        Returns:
            替换后的段落列表(已按 ordinal ASC 排序),供 route 直接拼响应。
        """
        # 1. 清空旧段落
        await self._session.execute(
            delete(ParagraphORM).where(ParagraphORM.article_version_id == version_id)
        )
        await self._session.flush()

        # 2. 插入占位 ordinal
        for index, p in enumerate(new_paragraphs, start=1):
            placeholder_ord = -index  # 负数占位
            orm = ParagraphORM(
                id=p.id,
                article_version_id=p.article_version_id,
                paragraph_id=p.paragraph_id,
                ordinal=placeholder_ord,
                content_md=p.content_md,
            )
            self._session.add(orm)
        await self._session.flush()

        # 3. 校正 ordinal 为正
        for index, p in enumerate(new_paragraphs, start=1):
            await self._session.execute(
                update(ParagraphORM)
                .where(ParagraphORM.id == p.id)
                .values(ordinal=index)
            )
        await self._session.flush()

        # 4. 回读
        return await self.list_for_version(version_id)
