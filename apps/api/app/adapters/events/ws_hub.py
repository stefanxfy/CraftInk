"""WSHub — per-task live + replay fan-out (US4 / T098 / T099).

`WSHub` is the seam between two sources of truth:

1. **History** (DB) — `EventStore.query(task_id, since=N)` returns the
   replay backlog. This is the source for clients connecting after a
   reconnect (`?since=last_sequence`) so they don't lose events that
   were emitted while they were offline.
2. **Live** (in-process pub/sub) — the `EventPublisher` fan-out (per
   `app.infrastructure.events.publisher.publisher`) pushes envelopes as
   they happen. The same module-level singleton is subscribed by all
   WS connections on the same task id.

The WebSocket route (`/ws/tasks/{task_id}`) calls
``WSHub.subscribe(task_id, since=...)`` and ``async for``s the
resulting generator. The generator yields ``(envelope, source)``
pairs where ``source`` is one of ``"backlog"`` / ``"live"`` — useful for
debug instrumentation and to dedupe overlapping replay + live
windows cleanly.

Single-process fan-out is deliberate for MVP. Cross-process deployments
must scale WS behind a sticky session router until Redis Streams /
NATS replaces the in-process publisher. See `docs/runbook.md` for
``WS_ROUTE_WORKERS=1``.

NOTE (2026-07): the cross-process gap above is now bridged by
``app/infrastructure/events/redis_bus.py`` — the Celery worker publishes
events to Redis Pub/Sub and ``RedisEventBridge`` (started in the FastAPI
lifespan) re-publishes them onto THIS in-process publisher. So this
module is unchanged: it still tails the local ``InMemoryEventPublisher``,
which the bridge keeps fed. The sticky-session / ``WS_ROUTE_WORKERS=1``
note still applies to scaling the WS tier itself.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator, TYPE_CHECKING

from app.adapters.events.envelope import TaskEventEnvelope
from app.adapters.events.auth_token import verify_ws_token
from app.domain.shared.errors import SecurityError, ValidationError
from app.infrastructure.events.publisher import publisher as _default_publisher

if TYPE_CHECKING:  # pragma: no cover
    from app.application.ports.event_publisher import EventPublisher
    from app.application.ports.event_store import EventStore


@dataclass(frozen=True)
class HubEvent:
    """One item yielded by ``WSHub.subscribe``. The ``source`` tag lets
    the WS route label frames so a client can show "backfilling…" UX."""

    envelope: TaskEventEnvelope
    source: str  # "backlog" | "live"

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source, "event": self.envelope.to_dict()}


class WSHub:
    """Glue layer: DB history + in-process live fan-out.

    Construction is parameter-light; the per-request runtime passes
    the EventStore in so the backlog query shares the request's DB
    transaction. The publisher defaults to the module-level singleton
    but can be overridden in tests.
    """

    def __init__(
        self,
        event_store: "EventStore",
        *,
        publisher: "EventPublisher | None" = None,
        backlog_limit: int = 1000,
    ) -> None:
        self._store = event_store
        self._publisher = publisher  # default = module singleton
        self._backlog_limit = backlog_limit

    @property
    def publisher(self) -> "EventPublisher":
        # ``_default_publisher`` is the module-level publisher *instance*
        # (imported at the top of this module), not a factory — so no call
        # parens. Tests pass an explicit ``publisher=`` to override.
        return self._publisher or _default_publisher

    async def authenticate_token(self, token: str) -> None:
        """Verify the WebSocket token. Raises ``SecurityError`` on bad /
        expired / malformed tokens; the WS route translates that into
        a 4408 (Policy Violation) close."""
        try:
            verify_ws_token(token)
        except SecurityError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SecurityError("WS_TOKEN_INVALID") from exc

    async def subscribe(
        self,
        task_id: uuid.UUID,
        *,
        since: int | None = None,
    ) -> AsyncIterator[HubEvent]:
        """Async generator that first replays the backlog (if any) and
        then tails the live publisher.

        ``since`` semantics:
        - ``None`` (or omitted): no replay — pure live
        - ``0``: replay everything (limited to ``backlog_limit``)
        - ``N`` (positive): replay ``sequence > N``
        - Negative raises ``ValidationError``

        The generator tears down on ``CancelledError`` (client
        disconnect) or normal completion, ensuring the publisher
        handler is unsubscribed.
        """
        if since is not None and since < 0:
            raise ValidationError(
                "since must be >= 0",
                details={"field": "since", "value": since},
            )

        topic = f"task:{task_id}"
        # Replay path: query EventStore once, yield each envelope.
        if since is not None:
            backlog = await self._store.query(
                task_id,
                since=since,
                limit=self._backlog_limit,
            )
            for env in backlog:
                yield HubEvent(envelope=env, source="backlog")
                # Let the consumer breathe; backlog of 1000 events can
                # otherwise saturate the network buffer.
                await asyncio.sleep(0)

        # Live path: enqueue envelopes off the publisher into a private
        # queue we own. We unsubscribe cleanly on generator exit.
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=512)
        cancelled = asyncio.Event()

        async def _on_message(env: dict[str, Any]) -> None:
            if cancelled.is_set():
                return
            try:
                queue.put_nowait(env)
            except asyncio.QueueFull:
                # Drop oldest + retry put to bound latency under bursts.
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    queue.put_nowait(env)
                except asyncio.QueueFull:
                    pass  # best-effort — REST replay backfills the gap

        self.publisher.subscribe(topic, _on_message)
        try:
            while True:
                payload = await queue.get()
                envelope = TaskEventEnvelope(
                    event_id=str(payload.get("event_id") or uuid.uuid4()),
                    task_id=str(payload.get("task_id") or task_id),
                    run_id=payload.get("run_id"),
                    type=str(payload.get("type") or ""),
                    sequence=int(payload.get("sequence") or 0),
                    occurred_at=str(
                        payload.get("occurred_at")
                        or "1970-01-01T00:00:00+00:00"
                    ),
                    payload=dict(payload.get("payload") or {}),
                )
                yield HubEvent(envelope=envelope, source="live")
        finally:
            cancelled.set()
            self.publisher.unsubscribe(topic, _on_message)


__all__ = ["WSHub", "HubEvent"]
