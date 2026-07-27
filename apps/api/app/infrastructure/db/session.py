"""Async SQLModel session/engine factory with graceful lifecycle."""
from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.core.settings import get_settings

logger = logging.getLogger(__name__)

# Set by the Celery ``worker_process_init`` signal handler so the very first
# ``get_engine()`` call inside a worker forks onto a NullPool. Without this,
# a connection cached in the pool keeps a Future bound to a closed event
# loop and SQLAlchemy's pre-ping raises "attached to a different loop".
_CELERY_WORKER_ENV = "CRAFTINK_CELERY_WORKER"

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_sync_session_factory: sessionmaker | None = None


def is_celery_worker() -> bool:
    """True when the calling process is a Celery worker child.

    Detection is via env var set by ``celery_signals._on_worker_process_init``
    (runs only in worker children after fork, before any task). Falls back
    to argv sniffing for ad-hoc ``celery worker`` invocations where the
    signal module hasn't been imported yet (defensive — should not happen
    in production because ``celery_app.conf.include`` forces the import).
    """
    if os.environ.get(_CELERY_WORKER_ENV) == "1":
        return True
    argv = " ".join(__import__("sys").argv).lower()
    return "celery" in argv and "worker" in argv


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        engine_kwargs: dict = {
            "echo": settings.db_echo,
            "pool_pre_ping": True,
            "future": True,
        }
        if is_celery_worker():
            # Worker tasks wrap their async body in ``asyncio.run`` per
            # invocation — each call creates and closes its own event loop.
            # A pooled connection would stay bound to the previous (now
            # closed) loop, so pre-ping raises
            # ``Future attached to a different loop``. NullPool hands out a
            # fresh connection per session and closes it on return, so
            # nothing leaks across loop boundaries.
            engine_kwargs["poolclass"] = NullPool
            logger.info("db session: Celery worker detected → NullPool")
        else:
            engine_kwargs["pool_size"] = settings.db_pool_size
            engine_kwargs["max_overflow"] = settings.db_pool_max_overflow
        _engine = create_async_engine(settings.database_url, **engine_kwargs)
    return _engine


def async_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI / worker dependency that yields one transaction per call.

    BUG-FE-4: previously this dependency never committed. Routes that only
    called `flush()` had their writes silently rolled back when the session
    closed. We now commit on success and rollback on exception so every
    route is genuinely a unit-of-work.
    """
    factory = async_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def transaction() -> AsyncIterator[AsyncSession]:
    """Programmatic context manager for unit-of-work boundaries."""
    factory = async_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None


def dispose_engine_sync() -> None:
    """Synchronous engine disposal for use from Celery's
    ``worker_process_init`` (post-fork, before any task has run).

    We can't ``await engine.dispose()`` here because no event loop exists
    yet in the freshly-forked worker. The underlying sync engine's pool
    is enough — closing its connections prevents the child from
    inheriting a pool that holds handles to sockets the parent might
    already have closed.
    """
    global _engine, _session_factory
    if _engine is not None:
        try:
            _engine.sync_engine.pool.dispose()
        except Exception:  # noqa: BLE001 — best-effort during fork bootstrap
            logger.warning("dispose_engine_sync: pool.dispose() raised", exc_info=True)
    _engine = None
    _session_factory = None
