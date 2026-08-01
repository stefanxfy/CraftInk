"""Unit tests for the Redis Pub/Sub event bridge (cross-process fan-out).

Hermetic: no real Redis. A duck-typed ``_FakeRedis`` records publishes and
feeds a ``_FakePubSub`` queue so the bridge's ``get_message`` loop has
something to consume. The producer + bridge logic is what we're verifying;
the real-Redis transport is exercised by the integration test
``tests/integration/test_event_live_bridge.py``.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest

from app.application.ports.event_publisher import (
    EventHandler,
    InMemoryEventPublisher,
)
from app.infrastructure.events.redis_bus import (
    _CHANNEL_PREFIX,
    RedisEventBridge,
    RedisEventPublisher,
    redis_publisher,
)


# ------------------------------------------------------------------
# Fakes
# ------------------------------------------------------------------


class _FakePubSub:
    """Mimics ``redis.asyncio.client.PubSub`` enough for the bridge loop."""

    def __init__(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._queue = queue
        self.psubscribed: list[str] = []
        self.punsubscribed: list[str] = []
        self.closed = False

    async def psubscribe(self, *patterns: str) -> None:
        self.psubscribed.extend(patterns)

    async def punsubscribe(self, *patterns: str) -> None:
        self.punsubscribed.extend(patterns)

    async def get_message(
        self, ignore_subscribe_messages: bool = True, timeout: float = 1.0
    ) -> dict[str, Any] | None:
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def aclose(self) -> None:
        self.closed = True


class _FakeRedis:
    """Records ``publish`` calls AND mirrors them into the bridge's pubsub
    queue (a real Redis does this server-side). Lets one fake play both
    producer and consumer roles in a single process."""

    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []
        self._queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.pubsub_obj = _FakePubSub(self._queue)

    async def publish(self, channel: str, payload: str) -> int:
        self.published.append((channel, payload))
        await self._queue.put(
            {
                "type": "pmessage",
                "pattern": "craftink:events:pub:task:*",
                "channel": channel,
                "data": payload,
            }
        )
        return 1

    def pubsub(self) -> _FakePubSub:
        return self.pubsub_obj


class _ExplodingRedis(_FakeRedis):
    async def publish(self, channel: str, payload: str) -> int:
        raise ConnectionError("redis is down (simulated)")


# ------------------------------------------------------------------
# Producer
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_publisher_publishes_to_namespaced_channel() -> None:
    fake = _FakeRedis()
    publisher = RedisEventPublisher(redis=fake)
    task_id = uuid.uuid4()
    envelope = {"type": "ARTICLE_WAITING_REVIEW", "task_id": str(task_id), "seq": 7}

    await publisher.publish(f"task:{task_id}", envelope)

    assert len(fake.published) == 1
    channel, payload = fake.published[0]
    assert channel == f"{_CHANNEL_PREFIX}task:{task_id}"
    assert json.loads(payload) == envelope


@pytest.mark.asyncio
async def test_publisher_swallows_errors_and_does_not_raise() -> None:
    """Fan-out is best-effort: a Redis outage must never break the run."""
    publisher = RedisEventPublisher(redis=_ExplodingRedis())
    # No assert needed beyond "did not raise".
    await publisher.publish("task:x", {"type": "TASK_COMPLETED"})


@pytest.mark.asyncio
async def test_publisher_subscribe_unsupported() -> None:
    publisher = RedisEventPublisher(redis=_FakeRedis())

    async def _h(_: dict[str, Any]) -> None:
        pass

    with pytest.raises(NotImplementedError):
        publisher.subscribe("task:x", _h)
    with pytest.raises(NotImplementedError):
        publisher.unsubscribe("task:x", _h)


# ------------------------------------------------------------------
# Default-publisher selection (publish.py wiring)
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_default_publisher_is_redis_when_enabled(monkeypatch) -> None:
    """When ``events_redis_enabled`` is true, ``publish_task_event``'s default
    fan-out is the cross-process Redis publisher (worker → web bridge)."""
    from app.core.settings import get_settings
    from app.infrastructure.events import publish as publish_mod

    monkeypatch.setenv("EVENTS_REDIS_ENABLED", "true")
    get_settings.cache_clear()
    try:
        pub = publish_mod._default_publisher()
        assert pub is redis_publisher
        assert isinstance(pub, RedisEventPublisher)
    finally:
        monkeypatch.setenv("EVENTS_REDIS_ENABLED", "false")
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_default_publisher_is_in_memory_when_disabled(monkeypatch) -> None:
    """When disabled (unit-test default), the default falls back to the
    in-process bus so tests stay hermetic."""
    from app.application.ports.event_publisher import InMemoryEventPublisher
    from app.core.settings import get_settings
    from app.infrastructure.events import publish as publish_mod
    from app.infrastructure.events.publisher import publisher as local_bus

    monkeypatch.setenv("EVENTS_REDIS_ENABLED", "false")
    get_settings.cache_clear()
    try:
        pub = publish_mod._default_publisher()
        assert pub is local_bus
        assert isinstance(pub, InMemoryEventPublisher)
    finally:
        get_settings.cache_clear()


# ------------------------------------------------------------------
# Bridge (consumer)
# ------------------------------------------------------------------


async def _wait_until(predicate: Any, *, timeout: float = 2.0) -> None:
    """Poll ``predicate`` until truthy (~10ms steps). Deterministic replacement
    for a fixed ``sleep`` that would flake under CI load."""
    for _ in range(int(timeout / 0.01)):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not met within timeout")


@pytest.mark.asyncio
async def test_bridge_republishes_redis_message_to_local_bus() -> None:
    """The end-to-end bridge contract: a Redis PUBLISH on
    ``craftink:events:pub:task:{id}`` reaches a subscriber on the LOCAL
    in-memory bus under the bare ``task:{id}`` topic."""
    fake = _FakeRedis()
    local_bus = InMemoryEventPublisher()
    bridge = RedisEventBridge(local_bus, redis=fake, poll_timeout=0.05)

    received: list[dict[str, Any]] = []
    done = asyncio.Event()

    async def handler(env: dict[str, Any]) -> None:
        received.append(env)
        done.set()

    task_id = uuid.uuid4()
    topic = f"task:{task_id}"
    local_bus.subscribe(topic, handler)

    await bridge.start()
    # Let the bridge reach its ``get_message`` await before we publish.
    await _wait_until(lambda: fake.pubsub_obj.psubscribed)

    envelope = {"type": "ARTICLE_WAITING_REVIEW", "task_id": str(task_id), "sequence": 9}
    # Publish through the SAME fake's producer side — it mirrors into the queue.
    await RedisEventPublisher(redis=fake).publish(topic, envelope)

    try:
        await asyncio.wait_for(done.wait(), timeout=2.0)
    finally:
        await bridge.stop()

    assert len(received) == 1
    assert received[0] == envelope
    assert received[0]["type"] == "ARTICLE_WAITING_REVIEW"
    # Clean shutdown: pubsub was unsubscribed + closed.
    assert fake.pubsub_obj.punsubscribed
    assert fake.pubsub_obj.closed


@pytest.mark.asyncio
async def test_bridge_skips_non_pmessage_frames() -> None:
    """Subscribe ACK frames (type ``psubscribe``) must be ignored — only
    ``pmessage`` carries a real publication."""
    fake = _FakeRedis()
    local_bus = InMemoryEventPublisher()
    bridge = RedisEventBridge(local_bus, redis=fake, poll_timeout=0.05)

    received: list[dict[str, Any]] = []

    async def handler(env: dict[str, Any]) -> None:
        received.append(env)

    topic = "task:abc"
    local_bus.subscribe(topic, handler)
    await bridge.start()
    await _wait_until(lambda: fake.pubsub_obj.psubscribed)

    # A subscribe-ACK frame the real server emits right after PSUBSCRIBE.
    await fake._queue.put({"type": "psubscribe", "pattern": "craftink:events:pub:task:*", "channel": None, "data": 1})
    # Then a real message.
    await fake._queue.put(
        {"type": "pmessage", "pattern": "craftink:events:pub:task:*", "channel": f"{_CHANNEL_PREFIX}{topic}", "data": json.dumps({"type": "USAGE_UPDATE"})}
    )
    try:
        await _wait_until(lambda: len(received) >= 1, timeout=2.0)
    finally:
        await bridge.stop()

    assert len(received) == 1
    assert received[0]["type"] == "USAGE_UPDATE"


@pytest.mark.asyncio
async def test_bridge_skips_bad_payload_without_dying() -> None:
    """A malformed payload is logged + skipped; the loop keeps running so the
    next valid message still lands."""
    fake = _FakeRedis()
    local_bus = InMemoryEventPublisher()
    bridge = RedisEventBridge(local_bus, redis=fake, poll_timeout=0.05)

    received: list[dict[str, Any]] = []
    done = asyncio.Event()

    async def handler(env: dict[str, Any]) -> None:
        received.append(env)
        done.set()

    topic = "task:xyz"
    local_bus.subscribe(topic, handler)
    await bridge.start()
    await _wait_until(lambda: fake.pubsub_obj.psubscribed)

    # Bad: not JSON.
    await fake._queue.put({"type": "pmessage", "pattern": "x", "channel": f"{_CHANNEL_PREFIX}{topic}", "data": "not-json{"})
    # Good: valid.
    await fake._queue.put({"type": "pmessage", "pattern": "x", "channel": f"{_CHANNEL_PREFIX}{topic}", "data": json.dumps({"type": "DRAFT_GENERATED"})})
    try:
        await asyncio.wait_for(done.wait(), timeout=2.0)
    finally:
        await bridge.stop()

    assert len(received) == 1
    assert received[0]["type"] == "DRAFT_GENERATED"


@pytest.mark.asyncio
async def test_bridge_stop_is_idempotent_and_clean() -> None:
    fake = _FakeRedis()
    bridge = RedisEventBridge(InMemoryEventPublisher(), redis=fake, poll_timeout=0.05)
    await bridge.start()
    # Wait until the loop has actually opened its pubsub + subscribed before
    # stopping — otherwise a fast start→stop cancels the task before it ever
    # creates the pubsub (then there's nothing to close, legitimately).
    await _wait_until(lambda: fake.pubsub_obj.psubscribed)
    await bridge.stop()
    # Second stop is a no-op (task already gone, pubsub already closed).
    await bridge.stop()
    assert fake.pubsub_obj.closed
    assert fake.pubsub_obj.punsubscribed


# ------------------------------------------------------------------
# Cross-loop resilience (celery worker) — 2026-08-01
# ------------------------------------------------------------------


def test_publisher_survives_consecutive_asyncio_runs(monkeypatch) -> None:
    """celery worker runs each task in a throwaway ``asyncio.run`` loop; the
    producer must not blow up with ``Event loop is closed`` by reusing a
    loop-bound client across the second loop. A loop-capturing fake stands
    in for real redis-py (which binds each connection to its first loop).

    Pre-fix: ``get_redis()`` returned a module singleton → the second
    ``asyncio.run`` reused a client bound to the first (closed) loop →
    ``RuntimeError: Event loop is closed`` from ``await client.publish``.
    Post-fix: worker mode returns a fresh client per call, so each publish
    binds its own loop. This fake forces that fresh-per-call shape and
    asserts neither publish raises.

    Sync test (not ``@pytest.mark.asyncio``) on purpose — ``asyncio.run``
    cannot be called from inside a running loop.
    """
    monkeypatch.setenv("CRAFTINK_CELERY_WORKER", "1")

    class _LoopBoundFake:
        """Records the loop it first saw; raises if awaited on a different
        loop — mimicking redis-py's behaviour on a closed loop."""

        def __init__(self) -> None:
            self._bound: asyncio.AbstractEventLoop | None = None

        async def publish(self, channel: str, payload: str) -> int:
            cur = asyncio.get_running_loop()
            if self._bound is None:
                self._bound = cur
            elif self._bound is not cur:
                raise RuntimeError("Event loop is closed")
            return 1

    import app.infrastructure.redis.client as rc

    monkeypatch.setattr(rc, "get_redis", lambda: _LoopBoundFake())

    from app.infrastructure.events.redis_bus import RedisEventPublisher

    async def _publish_once() -> None:
        await RedisEventPublisher().publish("task:x", {"type": "T"})

    # Two throwaway loops, like celery prefork dispatching two tasks.
    asyncio.run(_publish_once())  # loop A
    asyncio.run(_publish_once())  # loop B — pre-fix raised here
