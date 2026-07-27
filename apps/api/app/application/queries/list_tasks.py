"""ListTasksQuery + Handler (US4 / T095 / FR-019).

Per the plan the *real* implementation must:

1. Hit the database with the full WHERE clause (no Python-side post-filter
   that silently drops rows on page 2+ — see the legacy bug in
   ``task_queries.ListTasksHandler`` which overwrote total with
   ``len(rows)``).
2. Accept multiple statuses (UI filter chips) via a list parameter, not a
   single string.
3. Apply server-side ILIKE keyword matching on ``topic``.
4. Apply paginate + sort + order from the whitelist, validated against the
   ``article_task`` aggregate column-set. Unknown columns raise
   ``ValidationError`` before touching the DB so we never emit a SQL leak.

The Protocol definition lives in ``app/application/ports/task_repository``
(``search``/``count``); this handler is the only caller.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.domain.shared.errors import ValidationError
from app.domain.task.article_task import ArticleTask


# Whitelist mirrors the persisted article_tasks column-set. Adding a new
# sortable column means adding it here, not just extending SQL.
SORT_WHITELIST: frozenset[str] = frozenset({"updated_at", "created_at", "status", "topic"})
ORDER_WHITELIST: frozenset[str] = frozenset({"asc", "desc"})


@dataclass
class ListTasksQuery:
    statuses: list[str] | None = None
    keyword: str | None = None
    sort: str = "updated_at"
    order: str = "desc"
    page: int = 1
    page_size: int = 20


class ListTasksHandler:
    def __init__(self, task_repo) -> None:
        self._task_repo = task_repo

    async def handle(self, query: ListTasksQuery) -> tuple[list[ArticleTask], int]:
        if query.page < 1:
            raise ValidationError(
                "page must be >= 1",
                details={"field": "page", "value": query.page},
            )
        if not 1 <= query.page_size <= 100:
            raise ValidationError(
                "page_size must be 1..100",
                details={"field": "page_size", "value": query.page_size},
            )
        if query.sort not in SORT_WHITELIST:
            raise ValidationError(
                f"sort must be one of {sorted(SORT_WHITELIST)}",
                details={"field": "sort", "value": query.sort},
            )
        if query.order not in ORDER_WHITELIST:
            raise ValidationError(
                f"order must be one of {sorted(ORDER_WHITELIST)}",
                details={"field": "order", "value": query.order},
            )

        # Treat empty / missing status list as "no filter" so the SQL stays
        # simple and the index on `status` is not consulted.
        statuses = query.statuses if query.statuses else None
        keyword = query.keyword.strip() if query.keyword else None
        offset = (query.page - 1) * query.page_size

        rows = await self._task_repo.search(
            statuses=statuses,
            keyword=keyword,
            sort=query.sort,
            order=query.order,
            limit=query.page_size,
            offset=offset,
        )
        total = await self._task_repo.count(statuses=statuses, keyword=keyword)
        return rows, total
