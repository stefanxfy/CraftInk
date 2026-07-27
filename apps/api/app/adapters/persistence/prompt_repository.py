"""Persistence adapter for the prompt registry.

Backed by the existing ``system_config`` table (a dormant key-value JSONB
store migrated in alembic 0002 — see
``apps/api/app/infrastructure/db/models.py:47-56``). Each row is
keyed by ``prompt.<namespace>``; ``value_json`` carries the admin-edited
text; ``description`` carries a short Chinese label inherited from
:class:`PromptSpec.description`; ``updated_at`` is server-managed.

This is the only consumer of ``SystemConfig`` in the codebase, so the
dormant table (D-10 placeholder) finally has a job.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import SystemConfig
from app.infrastructure.prompts.registry import ALL_PROMPTS

logger = logging.getLogger(__name__)


class PromptRepositoryImpl:
    """SQLAlchemy adapter for ``system_config`` rows with key
    prefix ``prompt.``."""

    KEY_PREFIX = "prompt."

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ----- read -----

    async def list_all(self) -> list[SystemConfig]:
        rows = (
            await self._session.execute(
                select(SystemConfig)
                .where(SystemConfig.key.like(self.KEY_PREFIX + "%"))
                .order_by(SystemConfig.key.asc())
            )
        ).scalars().all()
        return list(rows)

    async def get(self, key: str) -> Optional[SystemConfig]:
        if not key.startswith(self.KEY_PREFIX):
            # Defence-in-depth — caller passed something we wouldn't
            # want to load. The route validates first; this is the
            # backstop.
            return None
        row = (
            await self._session.execute(
                select(SystemConfig).where(SystemConfig.key == key)
            )
        ).scalar_one_or_none()
        return row

    # ----- write -----

    async def upsert(
        self,
        *,
        key: str,
        text: str,
        description: str,
    ) -> SystemConfig:
        """Insert or update a ``prompt.<key>`` row.

        The handler calls this AFTER validating the input — we trust it
        here.

        Implementation uses a portable ``select + update/insert`` rather
        than ``INSERT ... ON CONFLICT`` because the test environment
        runs SQLite + the existing ``SystemConfig`` table is shared
        across both — keeps the same code path for unit + integration
        tests without an alembic-only branch.

        We commit-flush immediately so the route's ``Depends(get_session)``
        yield-commit at request end sees the row (per
        ``apps/api/app/infrastructure/db/session.py:BUG-FE-4``).
        """
        value_json: dict[str, Any] = {"text": text}
        row = await self.get(key)
        if row is None:
            row = SystemConfig(
                key=key,
                value_json=value_json,
                description=description,
            )
            self._session.add(row)
        else:
            row.value_json = value_json
            row.description = description
            # ``SystemConfig.updated_at`` only has an INSERT-time default
            # (``server_default=func.now()`` + ``default_factory``); neither
            # fires on UPDATE. Without an explicit refresh here the column
            # stays frozen at INSERT time, so the "上次更新" column in the
            # UI never advances on subsequent edits.
            row.updated_at = datetime.now(timezone.utc)
        await self._session.flush()
        logger.info("prompt_config upserted: key=%s len=%d", key, len(text))
        return row

    # ----- helpers -----

    @staticmethod
    def known_keys() -> list[str]:
        """Return the registry keys — used by the route layer to merge
        ``updated_at`` into :func:`registry.public_view`."""
        return sorted(ALL_PROMPTS)

    @staticmethod
    def description_for(key: str) -> str:
        spec = ALL_PROMPTS.get(key)
        return spec.description if spec else ""


__all__ = ["PromptRepositoryImpl"]