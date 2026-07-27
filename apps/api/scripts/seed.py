"""Seed dev fixtures: default writing style, sample LLM provider stub, sample material directory.

Usage:
    $ cd apps/api
    $ python scripts/seed.py

The script is idempotent — re-running is safe. It creates entries only when
none exist (e.g. style.name == '默认｜default') and otherwise no-ops.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from pathlib import Path

# Ensure the app package is importable when running from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loguru import logger

from app.core.settings import get_settings
from app.domain.knowledge.material import Directory
from app.domain.style.style import WritingStyle
from app.infrastructure.db.session import transaction

logging.basicConfig(level=getattr(logging, get_settings().log_level.upper(), logging.INFO))


async def seed_default_style(session) -> WritingStyle:
    from sqlalchemy import select

    from app.infrastructure.db.models import WritingStyleORM

    existing = (
        await session.execute(select(WritingStyleORM).where(WritingStyleORM.name == '默认｜default'))
    ).scalar_one_or_none()
    if existing is not None:
        logger.info('default writing style already exists, skipping')
        return WritingStyle(
            id=existing.id,
            name=existing.name,
            description=existing.description or '',
            owner_id=existing.owner_id,
        )

    style = WritingStyle(
        name='默认｜default',
        description='tone: 中正温和, rhythm: 中长句交错, structure: 引言→论证→结论',
        owner_id=uuid.uuid4(),
    )
    session.add(
        WritingStyleORM(id=style.id, name=style.name, description=style.description, owner_id=style.owner_id)
    )
    logger.info('created default writing style id={}', style.id)
    return style


async def seed_root_directory(session) -> Directory:
    from sqlalchemy import select

    from app.infrastructure.db.models import DirectoryORM

    existing = (
        await session.execute(select(DirectoryORM).where(DirectoryORM.path == '/root'))
    ).scalar_one_or_none()
    if existing is not None:
        return Directory(id=existing.id, name=existing.name, parent_id=existing.parent_id, path=existing.path)
    directory = Directory(name='root', parent_id=None, path='/root')
    session.add(DirectoryORM(id=directory.id, name=directory.name, parent_id=None, path=directory.path))
    logger.info('created root directory id={}', directory.id)
    return directory


async def main() -> None:
    async with transaction() as session:
        await seed_default_style(session)
        await seed_root_directory(session)
    logger.success('seed complete')


if __name__ == '__main__':
    asyncio.run(main())
