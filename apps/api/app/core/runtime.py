"""Process-runtime detection — shared, dependency-free helpers.

``is_celery_worker`` lived in ``app.infrastructure.db.session`` historically
(nearest-call convenience), but it is a *runtime-mode* question, not a DB
question. It now lives here so infrastructure modules (db, redis, ...) can
share it without one depending on another — e.g. ``redis/client.py`` needs it
to mirror the DB layer's NullPool strategy (don't reuse a loop-bound async
resource across celery's per-task ``asyncio.run`` loops).

Pure stdlib only: importing this module must never trigger app/settings/IO.
"""
from __future__ import annotations

import os
import sys

# Set by ``celery_signals._on_worker_process_init`` (runs only in worker
# children after fork, before any task). Falls back to argv sniffing for
# ad-hoc ``celery worker`` invocations where the signals module hasn't been
# imported yet (defensive — production wires it via celery_app.conf.include).
_CELERY_WORKER_ENV = "CRAFTINK_CELERY_WORKER"


def is_celery_worker() -> bool:
    """True when the calling process is a Celery worker child.

    Celery prefork children run each task through ``asyncio.run`` — each call
    creates and closes its own event loop. Any loop-bound async resource
    (asyncpg connection, redis-py connection, ``asyncio.Lock`` ...) cached at
    module scope gets bound to the first task's loop and dies on the next.
    Infrastructure that builds such resources checks this flag to avoid
    cross-loop reuse (DB: NullPool; redis: per-call fresh client).
    """
    if os.environ.get(_CELERY_WORKER_ENV) == "1":
        return True
    argv = " ".join(sys.argv).lower()
    return "celery" in argv and "worker" in argv


__all__ = ["is_celery_worker", "_CELERY_WORKER_ENV"]
