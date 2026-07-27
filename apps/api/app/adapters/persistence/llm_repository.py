"""LLM provider persistence adapter (US6)."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.llm.provider_config import LlmProviderConfig
from app.infrastructure.db.models import LlmProviderConfigORM


class LlmProviderRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, config_id: uuid.UUID) -> LlmProviderConfig | None:
        row = (
            await self._session.execute(
                select(LlmProviderConfigORM).where(LlmProviderConfigORM.id == config_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return self._from_orm(row)

    async def add(self, config: LlmProviderConfig) -> None:
        orm = LlmProviderConfigORM(
            id=config.id,
            display_name=config.display_name,
            preset_key=config.preset_key,
            base_url=config.base_url,
            api_key_ciphertext=config.api_key_ciphertext,
            model_name=config.model_name,
            temperature=int(round(config.temperature * 1000)),
            max_tokens=config.max_tokens,
            timeout_seconds=config.timeout_seconds,
            allow_private_network=config.allow_private_network,
            thinking_enabled=config.thinking_enabled,
            is_active=config.is_active,
        )
        self._session.add(orm)
        await self._session.flush()

    async def update(self, config: LlmProviderConfig) -> None:
        row = (
            await self._session.execute(
                select(LlmProviderConfigORM).where(LlmProviderConfigORM.id == config.id)
            )
        ).scalar_one()
        row.display_name = config.display_name
        row.base_url = config.base_url
        row.api_key_ciphertext = config.api_key_ciphertext
        row.model_name = config.model_name
        row.temperature = int(round(config.temperature * 1000))
        row.max_tokens = config.max_tokens
        row.timeout_seconds = config.timeout_seconds
        row.allow_private_network = config.allow_private_network
        row.thinking_enabled = config.thinking_enabled
        row.is_active = config.is_active
        await self._session.flush()

    async def list(self, *, only_active: bool = False) -> list[LlmProviderConfig]:
        stmt = select(LlmProviderConfigORM).order_by(LlmProviderConfigORM.display_name.asc())
        if only_active:
            stmt = stmt.where(LlmProviderConfigORM.is_active.is_(True))
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._from_orm(r) for r in rows]

    @staticmethod
    def _from_orm(row: LlmProviderConfigORM) -> LlmProviderConfig:
        return LlmProviderConfig(
            id=row.id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            display_name=row.display_name,
            preset_key=row.preset_key,
            base_url=row.base_url,
            api_key_ciphertext=row.api_key_ciphertext,
            model_name=row.model_name,
            temperature=(row.temperature or 700) / 1000.0,
            max_tokens=row.max_tokens,
            timeout_seconds=row.timeout_seconds,
            allow_private_network=row.allow_private_network,
            thinking_enabled=row.thinking_enabled,
            is_active=row.is_active,
        )
