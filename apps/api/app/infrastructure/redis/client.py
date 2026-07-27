"""Async Redis client with keyspace prefix + lazy health-check."""
from __future__ import annotations

import asyncio
import logging
from typing import Final

from redis.asyncio import Redis, from_url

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
_LOCK = asyncio.Lock()


def get_redis() -> Redis:
    global _CLIENT
    if _CLIENT is None:
        settings = get_settings()
        _CLIENT = from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            health_check_interval=15,
            socket_keepalive=True,
        )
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
