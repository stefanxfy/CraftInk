"""PostgresSaver wiring — US5 / T120 / SC-005.

LangGraph persists node outputs to a checkpointer keyed by a ``thread_id``
so the reflection loop can resume after a worker restart (SC-005).
``AsyncPostgresSaver.from_conn_string`` returns an *async context manager*
(not the saver directly), so we expose ``checkpoint_context()`` which
yields a ready, setup()-ed saver for the duration of a graph run.

The graph runner opens one checkpointer per run. For the MVP single-worker
deployment that is cheap and avoids singleton lifecycle bugs (the saver
owns a psycopg pool that must be closed cleanly).

``setup()`` is guarded by a process-level lock + ``asyncio.Lock`` so
concurrent runs (e.g. the 5-task concurrency test) don't race on the
``checkpoint_migrations`` bookkeeping table (its INSERT is not idempotent
under concurrency and raises a unique-violation).
"""
from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from typing import AsyncIterator

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.core.settings import get_settings


logger = logging.getLogger(__name__)

_setup_lock = threading.Lock()
_setup_done = False
_async_setup_lock = asyncio.Lock()


@asynccontextmanager
async def checkpoint_context() -> AsyncIterator[AsyncPostgresSaver]:
    """Yield a setup()-ed ``AsyncPostgresSaver`` for one graph run.

    The first caller in this process runs ``setup()`` (creates the
    checkpoint tables + the ``checkpoint_migrations`` bookkeeping row);
    later callers skip it. The bookkeeping INSERT is not concurrency-safe,
    so we serialise setup across both threads and the event loop.
    """
    global _setup_done
    url = get_settings().sync_database_url
    async with AsyncPostgresSaver.from_conn_string(url) as checkpointer:
        if not _setup_done:
            async with _async_setup_lock:
                if not _setup_done:
                    # Thread-level guard too: the test concurrency suite
                    # runs multiple asyncio loops in threads.
                    with _setup_lock:
                        await checkpointer.setup()
                    _setup_done = True
        yield checkpointer


__all__ = ["checkpoint_context"]