"""EventStore SQLAlchemy adapter (US4 / T096).

Writes events into ``task_events`` using ``INSERT ... RETURNING sequence,
occurred_at`` so the DB assigns the monotonic SERIAL PK + timestamp
atomically. Each row is enriched on the way out into the same
``TaskEventEnvelope`` wire format the WebSocket transport already speaks
— this means the REST events endpoint, the WS backlog, and the live
fan-out all share one shape.

``event_id`` is generated per envelope (caller's local UUID) — the column
is intentionally absent from the ORM because dedup is keyed on
``(task_id, sequence)``, not ``event_id``. Replaying an event re-emits a
fresh ``event_id`` (the client must dedupe by ``sequence``).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.events.envelope import TaskEventEnvelope
from app.infrastructure.db.models import TaskEventORM


def _ensure_uuid(value: uuid.UUID | str | None, *, field: str) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"event_store: {field} must be a UUID, got {value!r}") from exc


def _envelope_from_row(row: TaskEventORM, original_event_id: str | None = None) -> TaskEventEnvelope:
    return TaskEventEnvelope(
        event_id=original_event_id or str(uuid.uuid4()),
        task_id=str(row.task_id),
        run_id=str(row.run_id) if row.run_id else None,
        type=row.type,
        sequence=int(row.sequence),
        occurred_at=row.occurred_at.isoformat() if row.occurred_at else datetime.now(timezone.utc).isoformat(),
        payload=dict(row.payload_json or {}),
    )


class SQLEventStore:
    """SQLAlchemy-implemented EventStore. Bound to a per-request
    AsyncSession so events participate in the same transaction as the
    command handler that emitted them (no orphan events on rollback)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append(
        self,
        *,
        task_id: uuid.UUID,
        run_id: uuid.UUID | None,
        type_: str,
        payload: dict,
    ) -> TaskEventEnvelope:
        task_uuid = _ensure_uuid(task_id, field="task_id")
        run_uuid = _ensure_uuid(run_id, field="run_id")
        if task_uuid is None:
            raise ValueError("event_store.append: task_id is required")
        if not type_:
            raise ValueError("event_store.append: type_ is required")

        # Use plain ORM insert + flush, then read back. SQLAlchemy fills
        # the autoincrement PK server-side; the implicit RETURNING on
        # SQLite happens at flush time when we re-read via refresh.
        orm = TaskEventORM(
            task_id=task_uuid,
            run_id=run_uuid,
            type=type_,
            payload_json=dict(payload or {}),
        )
        self._session.add(orm)
        await self._session.flush()

        # Backfill sequence + occurred_at by SELECTing the inserted row.
        # On PG, INSERT ... RETURNING would do this in one round-trip; the
        # ORM flush approach keeps it dialect-agnostic.
        row = (
            await self._session.execute(
                select(TaskEventORM).where(TaskEventORM.sequence == orm.sequence)
            )
        ).scalar_one()
        return _envelope_from_row(row)

    async def query(
        self,
        task_id: uuid.UUID,
        *,
        since: int = 0,
        limit: int = 1000,
    ) -> list[TaskEventEnvelope]:
        if since < 0:
            raise ValueError("event_store.query: since must be >= 0")
        if not 1 <= limit <= 1000:
            raise ValueError("event_store.query: limit must be 1..1000")
        stmt = (
            select(TaskEventORM)
            .where(TaskEventORM.task_id == task_id, TaskEventORM.sequence > since)
            .order_by(TaskEventORM.sequence.asc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_envelope_from_row(r) for r in rows]
