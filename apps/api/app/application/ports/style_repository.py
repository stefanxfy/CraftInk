"""Writing style repository port."""
from __future__ import annotations

import uuid
from typing import Protocol

from app.domain.style.style import WritingStyle


class StyleRepository(Protocol):
    # ---------- writes ----------

    async def add_style(self, style: WritingStyle) -> None: ...
    async def update_style(self, style: WritingStyle) -> None: ...
    async def delete_style(self, style_id: uuid.UUID) -> None: ...

    # ---------- reads ----------

    async def get_style(self, style_id: uuid.UUID) -> WritingStyle | None: ...
    async def list_styles(
        self,
        *,
        keyword: str | None = None,
        owner_id: uuid.UUID | None = None,
        sort_by: str = "updated_at",
        order: str = "desc",
        limit: int = 100,
        offset: int = 0,
    ) -> list[WritingStyle]: ...
    async def count_styles(
        self,
        *,
        keyword: str | None = None,
        owner_id: uuid.UUID | None = None,
    ) -> int: ...
    async def count_tasks_referencing_style(self, style_id: uuid.UUID) -> int: ...
