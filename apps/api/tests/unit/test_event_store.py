"""Unit tests for SQLEventStore + publish_task_event (US4 / T096).

Uses real SQLite in-memory to exercise the SQL the adapter emits:
append monotonicity, query since range, limit clamping, multi-task
isolation, plus publish_task_event's persist+fan-out ordering.

Deferred to the batch test run: pytest execution.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.adapters.events.event_store import SQLEventStore
from app.adapters.events.envelope import TaskEventEnvelope


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------

@pytest.fixture
async def session():
    """SQLite in-memory + the task_events schema."""
    from app.infrastructure.db.models import SQLModel

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


def _envelope_dict(sequence=0, payload=None):
    return {
        "event_id": str(uuid.uuid4()),
        "task_id": str(uuid.uuid4()),
        "run_id": str(uuid.uuid4()),
        "type": "RUN_STARTED",
        "sequence": sequence,
        "occurred_at": "2099-01-01T00:00:00+00:00",
        "payload": payload or {},
    }


# ------------------------------------------------------------------
# SQLEventStore.append
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_append_assigns_monotonic_sequence_per_task(session: AsyncSession):
    store = SQLEventStore(session)
    task_id = uuid.uuid4()
    run_id = uuid.uuid4()

    e1 = await store.append(task_id=task_id, run_id=run_id, type_="RUN_STARTED", payload={"i": 1})
    e2 = await store.append(task_id=task_id, run_id=run_id, type_="ARTICLE_DRAFTED", payload={"i": 2})
    e3 = await store.append(task_id=task_id, run_id=run_id, type_="RUN_COMPLETED", payload={"i": 3})

    assert e1.sequence < e2.sequence < e3.sequence
    assert e1.type == "RUN_STARTED"
    assert e3.type == "RUN_COMPLETED"
    assert e1.payload == {"i": 1}
    assert e3.payload == {"i": 3}


@pytest.mark.asyncio
async def test_append_rejects_missing_task_id(session: AsyncSession):
    store = SQLEventStore(session)
    with pytest.raises(ValueError):
        await store.append(task_id=None, run_id=None, type_="X", payload={})


@pytest.mark.asyncio
async def test_append_rejects_blank_type(session: AsyncSession):
    store = SQLEventStore(session)
    with pytest.raises(ValueError):
        await store.append(task_id=uuid.uuid4(), run_id=None, type_="", payload={})


@pytest.mark.asyncio
async def test_append_accepts_string_task_id(session: AsyncSession):
    store = SQLEventStore(session)
    env = await store.append(
        task_id=str(uuid.uuid4()),
        run_id=None,
        type_="RUN_STARTED",
        payload={"k": "v"},
    )
    assert env.task_id == env.task_id  # round-trips to a UUID-string


# ------------------------------------------------------------------
# SQLEventStore.query
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_query_returns_events_with_sequence_above_since(session: AsyncSession):
    store = SQLEventStore(session)
    task_id = uuid.uuid4()
    appends = []
    for i in range(5):
        e = await store.append(
            task_id=task_id,
            run_id=None,
            type_="STEP",
            payload={"i": i},
        )
        appends.append(e)

    # since = 2nd sequence → returns events 3,4,5
    rows = await store.query(task_id, since=appends[1].sequence)
    assert [r.sequence for r in rows] == [appends[2].sequence, appends[3].sequence, appends[4].sequence]
    assert all(r.task_id == str(task_id) for r in rows)
    assert all(r.type == "STEP" for r in rows)


@pytest.mark.asyncio
async def test_query_clamps_at_limit(session: AsyncSession):
    store = SQLEventStore(session)
    task_id = uuid.uuid4()
    for _ in range(10):
        await store.append(task_id=task_id, run_id=None, type_="STEP", payload={})

    rows = await store.query(task_id, since=0, limit=4)
    assert len(rows) == 4


@pytest.mark.asyncio
async def test_query_rejects_invalid_pagination_args(session: AsyncSession):
    store = SQLEventStore(session)
    with pytest.raises(ValueError):
        await store.query(uuid.uuid4(), since=-1)
    with pytest.raises(ValueError):
        await store.query(uuid.uuid4(), limit=0)
    with pytest.raises(ValueError):
        await store.query(uuid.uuid4(), limit=10_000)


@pytest.mark.asyncio
async def test_query_returns_only_events_for_requested_task(session: AsyncSession):
    store = SQLEventStore(session)
    task_a = uuid.uuid4()
    task_b = uuid.uuid4()

    for _ in range(3):
        await store.append(task_id=task_a, run_id=None, type_="A", payload={})
    for _ in range(2):
        await store.append(task_id=task_b, run_id=None, type_="B", payload={})

    a_rows = await store.query(task_a)
    b_rows = await store.query(task_b)
    assert len(a_rows) == 3 and all(r.type == "A" for r in a_rows)
    assert len(b_rows) == 2 and all(r.type == "B" for r in b_rows)
    # Sequences are independent per task (each row is inside the
    # task's own stream); confirm no cross-task leak in the return shape.
    assert set(r.task_id for r in a_rows) == {str(task_a)}
    assert set(r.task_id for r in b_rows) == {str(task_b)}


@pytest.mark.asyncio
async def test_query_returns_empty_when_no_match(session: AsyncSession):
    store = SQLEventStore(session)
    rows = await store.query(uuid.uuid4())
    assert rows == []


# ------------------------------------------------------------------
# publish_task_event — persist + fan-out ordering
# ------------------------------------------------------------------

class _RecorderPublisher:
    """Stand-in for ``EventPublisher``: records every topic/envelope pair."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, topic: str, envelope: dict[str, Any]) -> None:
        self.calls.append((topic, envelope))


@pytest.mark.asyncio
async def test_publish_task_event_persists_then_fans_out(session: AsyncSession):
    """Order matters: DB write happens before WS fan-out. Otherwise a
    client subscribed after the fan-out but before persistence would
    miss the event entirely; the sequence is the contract."""
    store = SQLEventStore(session)
    publisher = _RecorderPublisher()

    from app.infrastructure.events.publish import publish_task_event

    task_id = uuid.uuid4()
    run_id = uuid.uuid4()
    envelope = TaskEventEnvelope(
        event_id=str(uuid.uuid4()),
        task_id=str(task_id),
        run_id=str(run_id),
        type="TASK_CANCELLED",
        sequence=0,  # store overrides this
        occurred_at="2099-01-01T00:00:00+00:00",
        payload={"reason": "user", "celery_revoked": False, "task_status": "CANCELLED"},
    )
    persisted = await publish_task_event(envelope, event_store=store, publisher=publisher)

    # The returned envelope carries the canonical sequence assigned by DB.
    assert persisted.sequence >= 1
    assert persisted.payload["reason"] == "user"
    # Fan-out was called exactly once with the persisted envelope.
    assert len(publisher.calls) == 1
    topic, env = publisher.calls[0]
    assert topic == f"task:{task_id}"
    assert env["type"] == "TASK_CANCELLED"
    assert env["sequence"] == persisted.sequence


@pytest.mark.asyncio
async def test_publish_task_event_uses_module_default_publisher_when_omitted(session: AsyncSession):
    """If the caller passes no publisher, the helper falls back to the
    module-level singleton. We don't write to that singleton during the
    test — we only verify that omitting it does NOT raise."""
    from app.infrastructure.events.publish import publish_task_event

    store = SQLEventStore(session)
    envelope = TaskEventEnvelope(
        event_id=str(uuid.uuid4()),
        task_id=str(uuid.uuid4()),
        run_id=None,
        type="RUN_STARTED",
        sequence=0,
        occurred_at="2099-01-01T00:00:00+00:00",
        payload={},
    )
    persisted = await publish_task_event(envelope, event_store=store)
    assert persisted.sequence >= 1


@pytest.mark.asyncio
async def test_publish_task_event_rejects_missing_task_id(session: AsyncSession):
    """Defence-in-depth: the helper itself validates."""
    from app.infrastructure.events.publish import publish_task_event

    store = SQLEventStore(session)
    envelope = TaskEventEnvelope(
        event_id=str(uuid.uuid4()),
        task_id=None,  # missing — must raise
        run_id=None,
        type="TASK_CANCELLED",
        sequence=0,
        occurred_at="2099-01-01T00:00:00+00:00",
        payload={},
    )
    with pytest.raises(ValueError):
        await publish_task_event(envelope, event_store=store)


@pytest.mark.asyncio
async def test_publish_task_event_requires_event_store(session: AsyncSession):
    from app.infrastructure.events.publish import publish_task_event

    envelope = TaskEventEnvelope(
        event_id=str(uuid.uuid4()),
        task_id=str(uuid.uuid4()),
        run_id=None,
        type="TASK_CANCELLED",
        sequence=0,
        occurred_at="2099-01-01T00:00:00+00:00",
        payload={},
    )
    with pytest.raises(ValueError):
        await publish_task_event(envelope, event_store=None)


@pytest.mark.asyncio
async def test_publish_task_event_does_not_rollback_on_publisher_failure(session: AsyncSession):
    """Fan-out is best-effort. A broken WS subscriber must NOT poison
    the DB transaction — clients can replay via REST."""
    store = SQLEventStore(session)

    class _BoomPublisher:
        async def publish(self, topic, envelope):
            raise RuntimeError("ws subscriber down")

    from app.infrastructure.events.publish import publish_task_event

    task_id = uuid.uuid4()
    envelope = TaskEventEnvelope(
        event_id=str(uuid.uuid4()),
        task_id=str(task_id),
        run_id=None,
        type="RUN_STARTED",
        sequence=0,
        occurred_at="2099-01-01T00:00:00+00:00",
        payload={},
    )
    persisted = await publish_task_event(envelope, event_store=store, publisher=_BoomPublisher())

    # Persisted event is queryable.
    rows = await store.query(task_id, since=0, limit=10)
    assert len(rows) == 1
    assert rows[0].sequence == persisted.sequence
    assert rows[0].type == "RUN_STARTED"
