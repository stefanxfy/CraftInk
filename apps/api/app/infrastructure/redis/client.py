"""Async Redis client with keyspace prefix + lazy health-check."""
from __future__ import annotations

import logging
from typing import Final

from redis.asyncio import Redis, from_url

from app.core.runtime import is_celery_worker
from app.core.settings import get_settings

logger = logging.getLogger(__name__)


class Keyspace:
    """Centralizes CraftInk's Redis key namespacing.

    Keeping them in one module avoids accidental key collisions between Celery
    broker, WS replay buffer, rate-limit and short-lived locks.
    """

    CELERY_DEFAULT: Final[str] = "craftink:celery:default"
    WS_RATE_LIMIT: Final[str] = "craftink:rl:ws:{user_id}"
    TASK_EVENT_BUFFER: Final[str] = "craftink:events:task:{task_id}:seq"
    TASK_CANCEL_TOKEN: Final[str] = "craftink:lock:task:{task_id}"
    LLM_KEYSPACE: Final[str] = "craftink:llm:{model}:bucket"


_CLIENT: Redis | None = None


def _build_client() -> Redis:
    """Construct a fresh ``redis.asyncio`` client from settings (no caching).

    Shared by the web singleton path and the celery-worker per-call path so
    the connection kwargs can never drift between them.
    """
    settings = get_settings()
    return from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        health_check_interval=15,
        socket_keepalive=True,
    )


def get_redis() -> Redis:
    """Return a redis client.

    Two strategies, mirroring the DB layer's NullPool decision
    (``app.infrastructure.db.session.get_engine``):

    * **Celery worker** — each task runs in a throwaway ``asyncio.run`` loop.
      A module-level singleton would bind to the first task's loop and die
      on the next task's loop, so ``await client.<cmd>(...)`` raises
      ``RuntimeError: Event loop is closed`` (this is the root cause of the
      wechat-token-cache + event-fan-out failures in publish/diagnose tasks).
      We hand out a FRESH client per call, bound to the current loop.
      redis-py 6.x binds each connection to ``get_running_loop()`` lazily on
      the first command, so a per-call client is loop-correct. Cheap: celery
      prefork children are serial (one loop at a time).
    * **Web process** — one long-lived loop for the whole lifespan, so cache
      a module singleton as before.
    """
    if is_celery_worker():
        return _build_client()
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = _build_client()
    return _CLIENT


async def healthcheck() -> bool:
    try:
        client = get_redis()
        return bool(await client.ping())
    except Exception as exc:  # noqa: BLE001
        logger.warning("redis healthcheck failed: %s", exc)
        return False


async def shutdown() -> None:
    global _CLIENT
    if _CLIENT is not None:
        await _CLIENT.aclose()
        _CLIENT = None
