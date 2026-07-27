"""EventStore port (US4 / T096).

The EventStore is the single writer for ``task_events`` rows. It owns the
``sequence`` field — the column is a SERIAL PK in PostgreSQL / `INTEGER
PRIMARY KEY AUTOINCREMENT` on SQLite, so the database is the source of
truth for monotonic ordering. No caller computes or assigns sequence
themselves; they always read what the DB returns from `INSERT ...
RETURNING sequence, occurred_at`.

The WebSocket transport's `WSHub.subscribe(... since=N)` (Step 4) reads
back from this store to deliver the replay backlog. The REST events route
``GET /v1/tasks/{id}/events?since=...`` is a thin wrapper around
``EventStore.query``.

Why a Protocol (not direct class injection): we want the route / handler
to remain testable with in-memory fakes (the cancel suite already wires
its own fake), and we want a future Redis Streams / Kafka impl to be a
drop-in replacement without touching call sites.
"""
from __future__ import annotations

import uuid
from typing import Protocol

from app.adapters.events.envelope import TaskEventEnvelope


class EventStore(Protocol):
    async def append(
        self,
        *,
        task_id: uuid.UUID,
        run_id: uuid.UUID | None,
        type_: str,
        payload: dict,
    ) -> TaskEventEnvelope:
        """Persist one event row. The returned envelope carries the
        canonical ``sequence`` and ``occurred_at`` assigned by the DB.
        Raises ``ValueError`` if the task_id / run_id type is wrong."""
        ...

    async def query(
        self,
        task_id: uuid.UUID,
        *,
        since: int = 0,
        limit: int = 1000,
    ) -> list[TaskEventEnvelope]:
        """Replay events with ``sequence > since`` ordered ascending.
        Backed by the composite index ``(task_id, sequence)``."""
        ...
