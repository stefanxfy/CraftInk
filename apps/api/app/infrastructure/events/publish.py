"""publish_task_event helper (US4 / T096).

Single entrypoint all command handlers and worker signals use to emit a
domain event. Doing this in one helper guarantees the side effects stay
in lockstep:

    1. Persist into EventStore (assigns monotonic sequence + DB timestamp).
    2. Fan-out via the in-process ``EventPublisher`` (subscribed by the
       WebSocket route's per-task queue).

If the publisher step raises, the DB write is *not* rolled back — the
sequence is the canonical ordering and the WS hub is best-effort (clients
can replay via REST). We log loudly so the gap is observable.

Why a helper (not direct EventStore + EventPublisher calls): cancel /
state-machine / Celery signals all need the same emission recipe, and
they all inherit the unit-test seam from one place. Tests inject a
FakeEventStore + FakePublisher through ``publisher=`` / ``event_store=``
overrides; production passes the per-request session.

Module-level default publisher: when ``settings.events_redis_enabled`` is
true (dev / prod) the fan-out goes through ``RedisEventPublisher`` so events
emitted by the Celery worker reach the web process's ``WSHub`` live tail
across the process boundary (see ``redis_bus.py``). When disabled (unit
tests) it falls back to the in-process ``InMemoryEventPublisher`` singleton
from ``.publisher`` so tests stay hermetic. Callers can always override with
an explicit ``publisher=`` (the test seam).
"""
from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.adapters.events.envelope import TaskEventEnvelope


if TYPE_CHECKING:  # pragma: no cover
    from app.application.ports.event_publisher import EventPublisher
    from app.application.ports.event_store import EventStore


# Module-level default publisher. Lazy import + settings read so construction
# is deferred to first publish (cheap, and avoids importing redis at module
# load in test collection).
def _default_publisher():
    from app.core.settings import get_settings

    if get_settings().events_redis_enabled:
        from app.infrastructure.events.redis_bus import redis_publisher

        return redis_publisher
    from app.infrastructure.events.publisher import publisher

    return publisher


async def publish_task_event(
    envelope: TaskEventEnvelope,
    *,
    event_store: "EventStore",
    publisher: "EventPublisher | None" = None,
) -> TaskEventEnvelope:
    """Persist + fan-out.

    Returns the envelope with the canonical ``sequence`` / ``occurred_at``
    that the EventStore assigned. Callers should ignore the return value
    unless they're logging — the mutation already happened on the
    in-memory envelope and the DB row.

    Args:
        envelope: A ``TaskEventEnvelope`` built from
            ``build_envelope(...)``.  ``task_id`` may be a UUID, a string,
            or ``None``; the helper normalises it. ``sequence`` is ignored
            on input — the store overrides it.
        event_store: The per-request store. Required.
        publisher: Optional fan-out target. Defaults to the module
            singleton. Pass an explicit fake in tests.
    """
    if event_store is None:
        raise ValueError("publish_task_event: event_store is required")

    task_id = uuid.UUID(str(envelope.task_id)) if envelope.task_id else None
    if task_id is None:
        raise ValueError("publish_task_event: envelope.task_id is required")

    run_id = uuid.UUID(str(envelope.run_id)) if envelope.run_id else None

    # 1. Persist into the store. The returned envelope carries the
    #    canonical sequence + occurred_at assigned by the DB.
    persisted = await event_store.append(
        task_id=task_id,
        run_id=run_id,
        type_=envelope.type,
        payload=dict(envelope.payload or {}),
    )

    # 2. Fan-out. WS subscribers listen on `task:{task_id}`; we send the
    #    persisted envelope's wire-format dict so all transports see the
    #    same payload.
    if publisher is None:
        publisher = _default_publisher()
    if publisher is not None:
        topic = f"task:{task_id}"
        try:
            await publisher.publish(topic, persisted.to_dict())
        except Exception as exc:  # noqa: BLE001
            # Fan-out is best-effort. Clients can replay via REST
            # GET /v1/tasks/{id}/events?since=N. We log loudly and move
            # on so the DB is not rolled back.
            logger.warning(
                "publish_task_event: fan-out failed for task={} type={} exc={}",
                task_id,
                persisted.type,
                exc,
            )

    logger.info(
        "publish_task_event: persisted type={} task={} seq={}",
        persisted.type,
        task_id,
        persisted.sequence,
    )
    return persisted


__all__ = ["publish_task_event"]
