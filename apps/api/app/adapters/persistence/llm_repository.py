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
            modality=config.modality,
            base_url=config.base_url,
            api_key_ciphertext=config.api_key_ciphertext,
            model_name=config.model_name,
            models=list(config.models),
            settings=dict(config.settings),
            allow_private_network=config.allow_private_network,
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
        row.preset_key = config.preset_key
        row.modality = config.modality
        row.base_url = config.base_url
        row.api_key_ciphertext = config.api_key_ciphertext
        row.model_name = config.model_name
        row.models = list(config.models)
        row.settings = dict(config.settings)
        row.allow_private_network = config.allow_private_network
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
            modality=row.modality,
            base_url=row.base_url,
            api_key_ciphertext=row.api_key_ciphertext,
            model_name=row.model_name,
            models=list(row.models or []),
            settings=dict(row.settings or {}),
            allow_private_network=row.allow_private_network,
            is_active=row.is_active,
        )
