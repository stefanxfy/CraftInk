"""Platform credential persistence adapter.

Mirrors ``WebSearchProviderRepositoryImpl``. Minimal CRUD — a platform
credential is a single active row per (platform, app_id) (single-user本地
应用, 无 failover 链), so there is no priority-ordered chain like the web
search orchestrator. ``get_by_platform`` resolves the active credential the
publisher uses at publish time.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.publishing.platform_credential import PlatformCredential
from app.infrastructure.db.models import PlatformCredentialORM


class PlatformCredentialRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, credential_id: uuid.UUID) -> PlatformCredential | None:
        row = (
            await self._session.execute(
                select(PlatformCredentialORM).where(
                    PlatformCredentialORM.id == credential_id
                )
            )
        ).scalar_one_or_none()
        return self._from_orm(row) if row else None

    async def get_by_platform(self, platform: str) -> PlatformCredential | None:
        """The active credential for a platform (单用户单平台单条)."""
        row = (
            await self._session.execute(
                select(PlatformCredentialORM).where(
                    PlatformCredentialORM.platform == platform,
                    PlatformCredentialORM.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        return self._from_orm(row) if row else None

    async def add(self, credential: PlatformCredential) -> None:
        self._session.add(self._to_orm(credential))
        await self._session.flush()

    async def update(self, credential: PlatformCredential) -> None:
        row = (
            await self._session.execute(
                select(PlatformCredentialORM).where(
                    PlatformCredentialORM.id == credential.id
                )
            )
        ).scalar_one()
        row.platform = credential.platform
        row.app_id = credential.app_id
        row.app_secret_ciphertext = credential.app_secret_ciphertext
        row.is_active = credential.is_active
        await self._session.flush()

    async def list(self, *, only_active: bool = False) -> list[PlatformCredential]:
        stmt = select(PlatformCredentialORM).order_by(
            PlatformCredentialORM.platform.asc(),
            PlatformCredentialORM.created_at.asc(),
        )
        if only_active:
            stmt = stmt.where(PlatformCredentialORM.is_active.is_(True))
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._from_orm(r) for r in rows]

    @staticmethod
    def _to_orm(c: PlatformCredential) -> PlatformCredentialORM:
        return PlatformCredentialORM(
            id=c.id,
            platform=c.platform,
            app_id=c.app_id,
            app_secret_ciphertext=c.app_secret_ciphertext,
            is_active=c.is_active,
        )

    @staticmethod
    def _from_orm(row: PlatformCredentialORM) -> PlatformCredential:
        return PlatformCredential(
            id=row.id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            platform=row.platform,
            app_id=row.app_id,
            app_secret_ciphertext=row.app_secret_ciphertext,
            is_active=row.is_active,
        )
