"""Web search provider persistence adapter.

Mirrors ``LlmProviderRepositoryImpl``. Adds ``list_active_ordered_by_priority``
for the orchestrator's failover lookup. Unlike the LLM repo, ``update`` writes
``last_connected_at`` so the TestConnection stamp actually persists (the LLM
repo omits that line — a latent bug we don't replicate here).
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.websearch.search_provider_config import WebSearchProviderConfig
from app.infrastructure.db.models import WebSearchProviderConfigORM


class WebSearchProviderRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, config_id: uuid.UUID) -> WebSearchProviderConfig | None:
        row = (
            await self._session.execute(
                select(WebSearchProviderConfigORM).where(
                    WebSearchProviderConfigORM.id == config_id
                )
            )
        ).scalar_one_or_none()
        return self._from_orm(row) if row else None

    async def add(self, config: WebSearchProviderConfig) -> None:
        self._session.add(self._to_orm(config))
        await self._session.flush()

    async def update(self, config: WebSearchProviderConfig) -> None:
        row = (
            await self._session.execute(
                select(WebSearchProviderConfigORM).where(
                    WebSearchProviderConfigORM.id == config.id
                )
            )
        ).scalar_one()
        row.display_name = config.display_name
        row.preset_key = config.preset_key
        row.base_url = config.base_url
        row.api_key_ciphertext = config.api_key_ciphertext
        row.count_default = config.count_default
        row.timeout_seconds = config.timeout_seconds
        row.freshness = config.freshness
        row.is_active = config.is_active
        row.priority = config.priority
        row.last_connected_at = config.last_connected_at
        await self._session.flush()

    async def list(self, *, only_active: bool = False) -> list[WebSearchProviderConfig]:
        stmt = select(WebSearchProviderConfigORM).order_by(
            WebSearchProviderConfigORM.priority.asc(),
            WebSearchProviderConfigORM.display_name.asc(),
        )
        if only_active:
            stmt = stmt.where(WebSearchProviderConfigORM.is_active.is_(True))
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._from_orm(r) for r in rows]

    async def list_active_ordered_by_priority(self) -> list[WebSearchProviderConfig]:
        """Failover chain for the orchestrator (active providers, priority asc)."""
        stmt = (
            select(WebSearchProviderConfigORM)
            .where(WebSearchProviderConfigORM.is_active.is_(True))
            .order_by(
                WebSearchProviderConfigORM.priority.asc(),
                WebSearchProviderConfigORM.created_at.asc(),
            )
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._from_orm(r) for r in rows]

    @staticmethod
    def _to_orm(c: WebSearchProviderConfig) -> WebSearchProviderConfigORM:
        return WebSearchProviderConfigORM(
            id=c.id,
            display_name=c.display_name,
            preset_key=c.preset_key,
            base_url=c.base_url,
            api_key_ciphertext=c.api_key_ciphertext,
            count_default=c.count_default,
            timeout_seconds=c.timeout_seconds,
            freshness=c.freshness,
            is_active=c.is_active,
            priority=c.priority,
            last_connected_at=c.last_connected_at,
        )

    @staticmethod
    def _from_orm(row: WebSearchProviderConfigORM) -> WebSearchProviderConfig:
        return WebSearchProviderConfig(
            id=row.id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            display_name=row.display_name,
            preset_key=row.preset_key,
            base_url=row.base_url,
            api_key_ciphertext=row.api_key_ciphertext,
            count_default=row.count_default,
            timeout_seconds=row.timeout_seconds,
            freshness=row.freshness,
            is_active=row.is_active,
            priority=row.priority,
            last_connected_at=row.last_connected_at,
        )
