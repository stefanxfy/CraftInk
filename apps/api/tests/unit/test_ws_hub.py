"""Unit tests for WSHub (US4 / T098).

Covers:
- ``authenticate_token`` happy + bad token paths
- ``subscribe`` backlog-first / live-tail semantics
- ``since`` edge cases (None / 0 / N / negative)
- multi-subscriber fan-out independence
- cleanup on generator exit (publisher.unsubscribe called)

Deferred to the batch test run: pytest execution.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from app.adapters.events.auth_token import issue_ws_token
from app.adapters.events.envelope import TaskEventEnvelope
from app.adapters.events.ws_hub import HubEvent, WSHub
from app.application.ports.event_publisher import (
    EventHandler,
    InMemoryEventPublisher,
)
from app.domain.shared.errors import SecurityError, ValidationError


# ------------------------------------------------------------------
# Fakes
# ------------------------------------------------------------------


class FakeEventStore:
    """In-memory EventStore Protocol fake. Stores envelopes in
    insertion order; ``query`` returns ``[e for e in rows if e.sequence > since]``
    ascending by sequence."""

    def __init__(self) -> None:
        self.rows: list[TaskEventEnvelope] = []
        self.next_seq: int = 1

    async def append(self, **kwargs: Any) -> TaskEventEnvelope:
        env = TaskEventEnvelope(
            event_id=str(uuid.uuid4()),
            task_id=str(kwargs.get("task_id") or uuid.uuid4()),
            run_id=str(kwargs.get("run_id") or uuid.uuid4()),
            type=str(kwargs.get("type_") or "TEST"),
            sequence=self.next_seq,
            occurred_at="2099-01-01T00:00:00+00:00",
            payload=dict(kwargs.get("payload") or {}),
        )
        self.next_seq += 1
        self.rows.append(env)
        return env

    async def query(
        self,
        task_id: uuid.UUID,
        *,
        since: int = 0,
        limit: int = 1000,
    ) -> list[TaskEventEnvelope]:
        return [e for e in self.rows if int(e.sequence) > since][:limit]


# ------------------------------------------------------------------
# authenticate_token
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_authenticate_token_accepts_valid_token() -> None:
    store = FakeEventStore()
    hub = WSHub(store)
    token = issue_ws_token("default", ttl_seconds=600)
    await hub.authenticate_token(token)  # no raise


@pytest.mark.asyncio
async def test_authenticate_token_rejects_malformed_token() -> None:
    store = FakeEventStore()
    hub = WSHub(store)
    with pytest.raises(SecurityError):
        await hub.authenticate_token("not.a.valid.token")


@pytest.mark.asyncio
async def test_authenticate_token_rejects_garbage_string() -> None:
    store = FakeEventStore()
    hub = WSHub(store)
    with pytest.raises(SecurityError):
        await hub.authenticate_token("@@@garbage@@@")


# ------------------------------------------------------------------
# subscribe: backlog semantics
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_subscribe_since_zero_replays_full_backlog() -> None:
    store = FakeEventStore()
    publisher = InMemoryEventPublisher()
    task_id = uuid.uuid4()
    # Pre-seed backlog (seq 1, 2, 3).
    await store.append(task_id=task_id, type_="RUN_STARTED", payload={"i": 1})
    await store.append(task_id=task_id, type_="RUNNING", payload={"i": 2})
    await store.append(task_id=task_id, type_="WAITING_REVIEW", payload={"i": 3})

    hub = WSHub(store, publisher=publisher)
    gen = hub.subscribe(task_id, since=0)
    try:
        first = await asyncio.wait_for(anext(gen), timeout=0.1)
    finally:
        await gen.aclose()
    assert isinstance(first, HubEvent)
    assert first.source == "backlog"
    assert first.envelope.type == "RUN_STARTED"


@pytest.mark.asyncio
async def test_subscribe_since_n_replays_only_newer_than_n() -> None:
    store = FakeEventStore()
    publisher = InMemoryEventPublisher()
    task_id = uuid.uuid4()
    await store.append(task_id=task_id, type_="RUN_STARTED", payload={"i": 1})
    await store.append(task_id=task_id, type_="RUNNING", payload={"i": 2})
    await store.append(task_id=task_id, type_="WAITING_REVIEW", payload={"i": 3})

    hub = WSHub(store, publisher=publisher)
    collected: list[HubEvent] = []
    gen = hub.subscribe(task_id, since=1)
    consumer = asyncio.create_task(_drain(gen, collected, max_items=2))
    # Don't publish anything — just consume the backlog.
    try:
        await asyncio.wait_for(consumer, timeout=0.5)
    finally:
        await gen.aclose()
    # Exactly 2 backlog events: seq 2 and seq 3.
    assert len(collected) == 2
    assert [e.envelope.sequence for e in collected] == [2, 3]
    assert all(e.source == "backlog" for e in collected)


@pytest.mark.asyncio
async def test_subscribe_since_none_skips_backlog() -> None:
    store = FakeEventStore()
    publisher = InMemoryEventPublisher()
    task_id = uuid.uuid4()
    await store.append(task_id=task_id, type_="RUN_STARTED", payload={"i": 1})

    hub = WSHub(store, publisher=publisher)
    gen = hub.subscribe(task_id, since=None)
    # Push a live envelope; should arrive even with empty backlog.
    live = TaskEventEnvelope(
        event_id=str(uuid.uuid4()),
        task_id=str(task_id),
        run_id=None,
        type="LIVE",
        sequence=42,
        occurred_at="2099-01-01T00:00:00+00:00",
        payload={"live": True},
    )
    consumer = asyncio.create_task(_first(gen))
    await asyncio.sleep(0)  # let subscribe wire up
    await publisher.publish(f"task:{task_id}", live.to_dict())
    try:
        item = await asyncio.wait_for(consumer, timeout=0.5)
    finally:
        await gen.aclose()
    assert item.source == "live"
    assert item.envelope.sequence == 42


@pytest.mark.asyncio
async def test_subscribe_negative_since_raises_validation_error() -> None:
    store = FakeEventStore()
    publisher = InMemoryEventPublisher()
    hub = WSHub(store, publisher=publisher)
    with pytest.raises(ValidationError):
        async for _ in hub.subscribe(uuid.uuid4(), since=-1):
            pass


# ------------------------------------------------------------------
# subscribe: live fan-out
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_subscribe_yields_live_after_backlog() -> None:
    store = FakeEventStore()
    publisher = InMemoryEventPublisher()
    task_id = uuid.uuid4()
    await store.append(task_id=task_id, type_="RUN_STARTED", payload={"i": 1})

    hub = WSHub(store, publisher=publisher)
    collected: list[HubEvent] = []
    gen = hub.subscribe(task_id, since=0)
    consumer = asyncio.create_task(_drain(gen, collected, max_items=2))
    # The generator registers its live subscription only AFTER draining the
    # backlog. ``sleep(0)`` is not enough to guarantee that registration has
    # run, so a publish immediately after could miss the subscriber. Poll
    # the publisher's handler list deterministically before publishing.
    await _wait_until_subscribed(publisher, f"task:{task_id}")
    live = TaskEventEnvelope(
        event_id=str(uuid.uuid4()),
        task_id=str(task_id),
        run_id=None,
        type="ARTICLE_WAITING_REVIEW",
        sequence=99,
        occurred_at="2099-01-01T00:00:00+00:00",
        payload={"v": 1},
    )
    await publisher.publish(f"task:{task_id}", live.to_dict())
    try:
        await asyncio.wait_for(consumer, timeout=0.5)
    finally:
        await gen.aclose()
    # First is backlog, second is live.
    assert len(collected) == 2
    assert collected[0].source == "backlog"
    assert collected[1].source == "live"
    assert collected[1].envelope.sequence == 99


@pytest.mark.asyncio
async def test_subscribe_two_subscribers_each_get_their_own_events() -> None:
    store = FakeEventStore()
    publisher = InMemoryEventPublisher()
    task_id = uuid.uuid4()

    hub_a = WSHub(store, publisher=publisher)
    hub_b = WSHub(store, publisher=publisher)

    got_a: list[HubEvent] = []
    got_b: list[HubEvent] = []
    gen_a = hub_a.subscribe(task_id, since=None)
    gen_b = hub_b.subscribe(task_id, since=None)
    ca = asyncio.create_task(_drain(gen_a, got_a, max_items=1))
    cb = asyncio.create_task(_drain(gen_b, got_b, max_items=1))
    await asyncio.sleep(0)  # let both subscribe
    live = TaskEventEnvelope(
        event_id=str(uuid.uuid4()),
        task_id=str(task_id),
        run_id=None,
        type="LIVE",
        sequence=7,
        occurred_at="2099-01-01T00:00:00+00:00",
        payload={},
    )
    await publisher.publish(f"task:{task_id}", live.to_dict())
    await asyncio.wait_for(asyncio.gather(ca, cb), timeout=0.5)
    await gen_a.aclose()
    await gen_b.aclose()
    assert got_a and got_b
    assert got_a[0].envelope.sequence == 7
    assert got_b[0].envelope.sequence == 7


@pytest.mark.asyncio
async def test_subscribe_cleanup_unsubscribes_on_generator_exit() -> None:
    store = FakeEventStore()
    publisher = InMemoryEventPublisher()
    task_id = uuid.uuid4()
    hub = WSHub(store, publisher=publisher)
    gen = hub.subscribe(task_id, since=None)
    # Pull one item to ensure subscribe registered.
    consumer = asyncio.create_task(_first(gen))
    await asyncio.sleep(0)
    assert publisher._handlers.get(f"task:{task_id}", [])
    consumer.cancel()
    try:
        await consumer
    except (asyncio.CancelledError, StopAsyncIteration):
        pass
    await gen.aclose()
    # After cleanup, no handlers remain on this topic.
    assert publisher._handlers.get(f"task:{task_id}", []) == []


# ------------------------------------------------------------------
# helpers
# ------------------------------------------------------------------


async def _drain(gen, sink: list, *, max_items: int) -> None:
    count = 0
    try:
        async for item in gen:
            sink.append(item)
            count += 1
            if count >= max_items:
                return
    except asyncio.CancelledError:
        return


async def _wait_until_subscribed(publisher: InMemoryEventPublisher, topic: str) -> None:
    """Block until ``publisher`` has at least one handler for ``topic``.

    WSHub.subscribe registers its live subscription lazily — only after the
    backlog drain completes. Tests that publish a live event must wait for
    that registration or the event is dropped (the publisher fans out to an
    empty handler list). Polling the handler list is deterministic; a fixed
    ``sleep`` would be flaky under CI load.
    """
    for _ in range(200):  # ~2s ceiling
        if publisher._handlers.get(topic):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"no subscriber registered for topic {topic}")


async def _first(gen):
    async for item in gen:
        return item
    raise AssertionError("generator yielded nothing")
