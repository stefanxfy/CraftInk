"""Integration tests: the Redis Pub/Sub bridge delivers task events across the
process boundary against a LIVE Redis.

These are the acceptance tests for the "task is WAITING_REVIEW but the page
only updates on refresh" bug. They prove the real transport the fix relies on:

    RedisEventPublisher.publish  (worker / web-command side)
      → redis PUBLISH craftink:events:pub:task:{id}
      → RedisEventBridge (web process, real Redis pubsub)
      → local InMemoryEventPublisher
      → WSHub's live tail  (= the component ``/ws/tasks/{id}`` reads)

Each test gets its OWN ``redis.asyncio`` client (the ``live_redis`` fixture)
rather than the module-level ``get_redis()`` singleton. pytest-asyncio gives
every test a fresh event loop; a client bound to loop A cannot be reused on
loop B, so a per-test client keeps these hermetic and deterministic.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
import pytest_asyncio

from app.adapters.events.envelope import build_envelope
from app.adapters.events.ws_hub import WSHub
from app.application.ports.event_publisher import InMemoryEventPublisher
from app.infrastructure.events.publish import publish_task_event
from app.infrastructure.events.redis_bus import (
    RedisEventBridge,
    RedisEventPublisher,
)


class _FakeEventStore:
    """Minimal EventStore: only ``append`` is exercised by
    ``publish_task_event``; returns a persisted-shape envelope with a
    monotonic sequence (the DB does this for real in production)."""

    def __init__(self) -> None:
        self.next_seq = 1

    async def append(self, **kwargs: Any) -> Any:
        from app.adapters.events.envelope import TaskEventEnvelope

        env = TaskEventEnvelope(
            event_id=str(uuid.uuid4()),
            task_id=str(kwargs.get("task_id") or uuid.uuid4()),
            run_id=kwargs.get("run_id"),
            type=str(kwargs.get("type_") or "TEST"),
            sequence=self.next_seq,
            occurred_at="2099-01-01T00:00:00+00:00",
            payload=dict(kwargs.get("payload") or {}),
        )
        self.next_seq += 1
        return env


@pytest_asyncio.fixture
async def live_redis():
    """A fresh Redis client bound to THIS test's loop, or skip if no Redis.

    Narrowed skip: only a genuine connection failure skips. Any other error
    (e.g. a bug in the client wiring) must surface as a real failure, not a
    misleading "no Redis" skip."""
    import redis.asyncio as aioredis

    from app.core.settings import get_settings

    client = aioredis.from_url(get_settings().redis_url, decode_responses=True)
    try:
        await asyncio.wait_for(client.ping(), timeout=2)
    except (ConnectionError, OSError, asyncio.TimeoutError) as exc:
        await client.aclose()
        pytest.skip(f"requires a live Redis (redis_url): {exc}")
    yield client
    await client.aclose()


@pytest.mark.asyncio
async def test_live_bridge_delivers_article_waiting_review(live_redis) -> None:
    task_id = uuid.uuid4()
    topic = f"task:{task_id}"

    local_bus = InMemoryEventPublisher()
    received: list[dict[str, Any]] = []
    done = asyncio.Event()

    async def handler(env: dict[str, Any]) -> None:
        received.append(env)
        done.set()

    local_bus.subscribe(topic, handler)

    bridge = RedisEventBridge(local_bus=local_bus, redis=live_redis, poll_timeout=0.1)
    await bridge.start()

    envelope = build_envelope(
        type_="ARTICLE_WAITING_REVIEW",
        task_id=task_id,
        run_id=None,
        sequence=0,
        payload={"article_version_id": str(uuid.uuid4())},
    )
    store = _FakeEventStore()
    producer = RedisEventPublisher(redis=live_redis)

    try:
        # Retry-publish to absorb the PSUBSCRIBE race: messages published
        # before the server has registered the pattern subscription are
        # dropped by Redis. The subscriber fires on the first delivery, so
        # the loop exits immediately in the common case.
        loop = asyncio.get_event_loop()
        deadline = loop.time() + 3.0
        while not done.is_set() and loop.time() < deadline:
            await publish_task_event(envelope, event_store=store, publisher=producer)
            if done.is_set():
                break
            await asyncio.sleep(0.1)
        assert done.is_set(), "ARTICLE_WAITING_REVIEW never reached the local bus via Redis"
    finally:
        await bridge.stop()

    assert received, "no envelope delivered through the bridge"
    assert received[0]["type"] == "ARTICLE_WAITING_REVIEW"
    assert received[0]["task_id"] == str(task_id)


@pytest.mark.asyncio
async def test_without_bridge_local_bus_receives_nothing(live_redis) -> None:
    """Negative control: if the bridge is NOT running (the pre-fix state),
    a Redis PUBLISH does not reach the local in-process bus — confirming the
    bridge is the component that closes the cross-process gap."""
    task_id = uuid.uuid4()
    local_bus = InMemoryEventPublisher()
    received: list[dict[str, Any]] = []

    async def handler(env: dict[str, Any]) -> None:
        received.append(env)

    local_bus.subscribe(f"task:{task_id}", handler)

    producer = RedisEventPublisher(redis=live_redis)
    # No bridge started — publish straight to Redis.
    await producer.publish(
        f"task:{task_id}",
        {"type": "ARTICLE_WAITING_REVIEW", "task_id": str(task_id)},
    )
    # Give any (incorrect) delivery time to arrive.
    await asyncio.sleep(0.3)
    assert received == [], "local bus should not receive without the bridge running"


@pytest.mark.asyncio
async def test_bridge_feeds_real_wshub_live_tail(live_redis) -> None:
    """The acceptance path for the reported bug: a Redis-published event
    reaches ``WSHub.subscribe``'s LIVE tail (source="live") via the bridge —
    exactly the component the ``/ws/tasks/{id}`` route reads. Proves the full
    chain ``RedisEventPublisher → Redis → bridge → local bus → WSHub``."""
    local_bus = InMemoryEventPublisher()
    hub = WSHub(_FakeEventStore(), publisher=local_bus)
    task_id = uuid.uuid4()
    topic = f"task:{task_id}"

    received: list[Any] = []
    gen = hub.subscribe(task_id, since=None)  # live-only — no backlog

    async def _consume() -> None:
        async for item in gen:
            received.append(item)
            return

    consumer = asyncio.create_task(_consume())

    # Wait for WSHub to register its live subscription on local_bus (it does
    # so lazily — subscribe() registers only once the generator is iterated).
    for _ in range(200):
        if local_bus._handlers.get(topic):
            break
        await asyncio.sleep(0.01)
    else:
        await _cancel(consumer, gen)
        pytest.fail("WSHub did not register its live subscription in time")

    bridge = RedisEventBridge(local_bus=local_bus, redis=live_redis, poll_timeout=0.1)
    await bridge.start()
    producer = RedisEventPublisher(redis=live_redis)

    try:
        # Retry-publish to absorb the Redis PSUBSCRIBE race + the bridge's
        # poll loop (get_message wakes every poll_timeout).
        loop = asyncio.get_event_loop()
        deadline = loop.time() + 4.0
        payload = {"type": "ARTICLE_WAITING_REVIEW", "task_id": str(task_id), "sequence": 1}
        while not received and loop.time() < deadline:
            await producer.publish(topic, payload)
            await asyncio.sleep(0.1)
        assert received, "WSHub live tail never received the bridged event"
    finally:
        await _cancel(consumer, gen)
        await bridge.stop()

    item = received[0]
    assert item.source == "live"
    assert item.envelope.type == "ARTICLE_WAITING_REVIEW"
    assert str(item.envelope.task_id) == str(task_id)


@pytest.mark.asyncio
async def test_real_lifespan_starts_bridge_feeding_ws_singleton(monkeypatch) -> None:
    """Drives the REAL ``app.main.lifespan`` (not a hand-built bridge) to prove
    the startup wiring: lifespan starts a ``RedisEventBridge`` that feeds the
    module-level ``publisher`` singleton — the same one ``WSHub`` reads by
    default. A Redis publish from a fresh client (a stand-in for the worker
    process) then lands on a ``WSHub`` live subscription. This is the closest
    automated equivalent to the manual two-process E2E."""
    import redis.asyncio as aioredis
    from types import SimpleNamespace

    from app.core.settings import get_settings
    from app.infrastructure.events.publisher import publisher as local_bus
    from app.infrastructure.redis.client import shutdown as shutdown_redis
    from app.main import lifespan

    pub_client = aioredis.from_url(get_settings().redis_url, decode_responses=True)
    try:
        await asyncio.wait_for(pub_client.ping(), timeout=2)
    except (ConnectionError, OSError, asyncio.TimeoutError) as exc:
        await pub_client.aclose()
        pytest.skip(f"requires a live Redis: {exc}")

    monkeypatch.setenv("EVENTS_REDIS_ENABLED", "true")
    get_settings.cache_clear()

    hub = WSHub(_FakeEventStore(), publisher=local_bus)
    task_id = uuid.uuid4()
    topic = f"task:{task_id}"
    received: list[Any] = []
    gen = hub.subscribe(task_id, since=None)

    async def _consume() -> None:
        async for item in gen:
            received.append(item)
            return

    consumer = asyncio.create_task(_consume())
    for _ in range(200):
        if local_bus._handlers.get(topic):
            break
        await asyncio.sleep(0.01)
    else:
        await _cancel(consumer, gen)
        pytest.fail("WSHub did not register its live subscription in time")

    producer = RedisEventPublisher(redis=pub_client)
    fake_app = SimpleNamespace(state=SimpleNamespace())
    try:
        # Entering the real lifespan starts the bridge in THIS loop.
        async with lifespan(fake_app):
            loop = asyncio.get_event_loop()
            deadline = loop.time() + 4.0
            payload = {"type": "ARTICLE_WAITING_REVIEW", "task_id": str(task_id), "sequence": 1}
            while not received and loop.time() < deadline:
                await producer.publish(topic, payload)
                await asyncio.sleep(0.1)
            assert received, "lifespan bridge did not deliver the Redis-published event to WSHub"
    finally:
        await _cancel(consumer, gen)
        await pub_client.aclose()
        # Reset the get_redis() singleton (now bound to this loop) + settings so
        # no state leaks into later tests.
        await shutdown_redis()
        monkeypatch.setenv("EVENTS_REDIS_ENABLED", "false")
        get_settings.cache_clear()

    assert received[0].source == "live"
    assert received[0].envelope.type == "ARTICLE_WAITING_REVIEW"


async def _cancel(consumer: asyncio.Task, gen: Any) -> None:
    consumer.cancel()
    try:
        await consumer
    except (asyncio.CancelledError, StopAsyncIteration):
        pass
    await gen.aclose()
    consumer.cancel()
    try:
        await consumer
    except (asyncio.CancelledError, StopAsyncIteration):
        pass
    await gen.aclose()
