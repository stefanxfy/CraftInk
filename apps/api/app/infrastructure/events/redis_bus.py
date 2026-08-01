"""Redis Pub/Sub bridge for cross-process task-event fan-out.

Replaces the in-process ``InMemoryEventPublisher`` as the *transport* between
the Celery worker (where task runs emit events like ``ARTICLE_WAITING_REVIEW``)
and the FastAPI web process (where the WebSocket connections live). Without
this bridge the worker's ``publish()`` lands on its own in-process singleton
and never reaches the web process's ``WSHub`` live tail — the root cause of
"task is WAITING_REVIEW but the page only updates on refresh".

Two roles, one module:

* **Producer** — :class:`RedisEventPublisher.publish` does
  ``redis PUBLISH craftink:events:pub:{topic} <json>``. Best-effort: a
  connection failure is logged and swallowed (the DB row is already written
  by ``publish_task_event``; REST replay + WS ``?since=N`` backfill remain
  authoritative). This is the default fan-out target in ``publish_task_event``.

* **Consumer** — :class:`RedisEventBridge` runs in the web process lifespan.
  It ``PSUBSCRIBE craftink:events:pub:task:*`` and re-publishes each message
  into the *local* :class:`~app.application.ports.event_publisher.InMemoryEventPublisher`
  singleton that ``WSHub`` already subscribes to. ``WSHub`` itself is unchanged
  — that is the whole point of the bridge (surgical change, no edits to WSHub
  or its tests).

The local in-process bus stays the consumer-side fan-out (one socket per task
lives in one process); Redis is only the cross-process hop.
"""
from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:  # pragma: no cover
    from redis.asyncio import Redis

    from app.application.ports.event_publisher import EventPublisher


# Channel namespace. Prefixed so it can't collide with Celery broker keys or
# the rate-limit / lock keys in ``Keyspace`` (see redis/client.py).
_CHANNEL_PREFIX = "craftink:events:pub:"
_TASK_PATTERN = f"{_CHANNEL_PREFIX}task:*"


class RedisEventPublisher:
    """Producer side: fan an envelope onto a Redis pub/sub channel.

    Implements the ``EventPublisher`` Protocol's ``publish`` so it can be the
    default target of ``publish_task_event``. ``subscribe`` / ``unsubscribe``
    are intentionally unsupported — the producer only publishes; consumption
    is ``RedisEventBridge`` feeding the local in-memory bus.
    """

    def __init__(self, redis: "Redis | None" = None) -> None:
        # Lazy: falls back to the shared ``get_redis()`` singleton on first
        # publish so construction is cheap and test-safe (tests pass a fake).
        self._redis = redis

    def _client(self) -> "Redis":
        if self._redis is not None:
            return self._redis
        from app.infrastructure.redis.client import get_redis

        return get_redis()

    async def publish(self, topic: str, envelope: dict[str, Any]) -> None:
        channel = f"{_CHANNEL_PREFIX}{topic}"
        payload = json.dumps(envelope, ensure_ascii=False)
        client = self._client()
        # No loop-boundary check needed: ``get_redis()`` already hands the
        # celery worker a fresh per-call client (bound to the current loop),
        # and the web process reuses one long-lived singleton. The old
        # ``_client_bound_to_closed_loop`` detector here was dead code on
        # redis-py 6.x (no ``pool._lookups``) — removed alongside this branch.
        try:
            await client.publish(channel, payload)
        except Exception as exc:  # noqa: BLE001 — best-effort, must not break the run
            logger.warning(
                "RedisEventPublisher: publish failed (topic={}): {}", topic, exc
            )

    def subscribe(self, topic: str, handler: Any) -> None:  # noqa: ARG002
        # intentionally stubbed: producer-only. Consumer fan-out is the local
        # in-memory bus fed by ``RedisEventBridge``.
        raise NotImplementedError(
            "RedisEventPublisher is producer-only; use RedisEventBridge for consumption"
        )

    def unsubscribe(self, topic: str, handler: Any) -> None:  # noqa: ARG002
        raise NotImplementedError(
            "RedisEventPublisher is producer-only; use RedisEventBridge for consumption"
        )


class RedisEventBridge:
    """Consumer side: tail a Redis pub/sub pattern into a local EventPublisher.

    Started once in the FastAPI lifespan (``app/main.py``). One
    ``PSUBSCRIBE`` catches every task channel; each message is decoded and
    re-published onto ``local_bus`` under its bare ``task:{id}`` topic —
    exactly what ``WSHub.subscribe`` listens for. The bridge keeps running
    until ``stop()``; a single bad message or subscriber is logged and
    skipped so one failure can't silence the whole live channel.
    """

    def __init__(
        self,
        local_bus: "EventPublisher",
        *,
        redis: "Redis | None" = None,
        poll_timeout: float = 1.0,
    ) -> None:
        self._local_bus = local_bus
        self._redis = redis
        self._poll_timeout = poll_timeout
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._pubsub: Any = None

    def _client(self) -> "Redis":
        if self._redis is not None:
            return self._redis
        from app.infrastructure.redis.client import get_redis

        return get_redis()

    async def start(self) -> None:
        """Spawn the background consumer task. Idempotent."""
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="redis-event-bridge")

    async def stop(self) -> None:
        """Cooperative + cancel shutdown; closes the pubsub connection."""
        self._stop.set()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self._close_pubsub()

    async def _close_pubsub(self) -> None:
        if self._pubsub is None:
            return
        try:
            await self._pubsub.aclose()
        except Exception:  # noqa: BLE001
            pass
        self._pubsub = None

    async def _run(self) -> None:
        client = self._client()
        self._pubsub = client.pubsub()
        try:
            await self._pubsub.psubscribe(_TASK_PATTERN)
            logger.info("RedisEventBridge: subscribed to {}", _TASK_PATTERN)
            while not self._stop.is_set():
                message = await self._pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=self._poll_timeout,
                )
                if message is None:
                    continue
                if message.get("type") != "pmessage":
                    continue
                await self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("RedisEventBridge: loop crashed: {}", exc)
        finally:
            if self._pubsub is not None:
                try:
                    await self._pubsub.punsubscribe(_TASK_PATTERN)
                except Exception:  # noqa: BLE001
                    pass

    async def _dispatch(self, message: dict[str, Any]) -> None:
        channel = message.get("channel")
        data = message.get("data")
        if not channel or data is None:
            return
        # ``decode_responses=True`` → channel/data are str. Be defensive anyway.
        channel_s = channel if isinstance(channel, str) else str(channel)
        topic = channel_s[len(_CHANNEL_PREFIX) :]
        try:
            envelope = (
                json.loads(data)
                if isinstance(data, (str, bytes, bytearray))
                else data
            )
        except (json.JSONDecodeError, TypeError) as exc:
            logger.warning("RedisEventBridge: bad payload on {}: {}", channel_s, exc)
            return
        if not isinstance(envelope, dict):
            logger.warning(
                "RedisEventBridge: non-dict payload on {}: {!r}", channel_s, envelope
            )
            return
        try:
            await self._local_bus.publish(topic, envelope)
        except Exception as exc:  # noqa: BLE001 — one bad subscriber must not kill the bridge
            logger.warning(
                "RedisEventBridge: local publish failed (topic={}): {}", topic, exc
            )


# Module-level producer singleton. ``publish_task_event``'s default fan-out
# target when ``settings.events_redis_enabled`` is true.
redis_publisher = RedisEventPublisher()


__all__ = ["RedisEventPublisher", "RedisEventBridge", "redis_publisher"]
