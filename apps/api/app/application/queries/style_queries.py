"""Style read queries (US2 / FR-004).

Pure read-side orchestrations over StyleRepository. They intentionally do not
touch the LLM provider, do not emit events, and do not mutate state.

Revised 2026-07: the version chain and optimization-proposal features were
removed, so the only read paths are list + detail (both return the single
mutable WritingStyle row).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.shared.errors import NotFoundError
from app.domain.style.style import WritingStyle


@dataclass
class ListStylesQuery:
    keyword: str | None = None
    owner_id: uuid.UUID | None = None
    sort_by: str = "updated_at"
    order: str = "desc"
    limit: int = 100
    offset: int = 0


class ListStylesHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: ListStylesQuery) -> tuple[list[WritingStyle], int]:
        items = await self._style_repo.list_styles(
            keyword=cmd.keyword,
            owner_id=cmd.owner_id,
            sort_by=cmd.sort_by,
            order=cmd.order,
            limit=cmd.limit,
            offset=cmd.offset,
        )
        total = await self._style_repo.count_styles(
            keyword=cmd.keyword,
            owner_id=cmd.owner_id,
        )
        return items, total


@dataclass
class GetStyleDetailQuery:
    style_id: uuid.UUID


class GetStyleDetailHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: GetStyleDetailQuery) -> WritingStyle:
        style = await self._style_repo.get_style(cmd.style_id)
        if style is None:
            raise NotFoundError(
                f"style {cmd.style_id} not found",
                details={"style_id": str(cmd.style_id)},
            )
        return style
