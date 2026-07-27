"""Task event HTTP routes (T019 / US4 / T092 / T096).

GET /v1/tasks/{task_id}/events?since={sequence}&limit={K}

Returns the append-only event log rows matching ``sequence > since``
ordered ascending by sequence, capped at ``limit`` (default 200, max
1000). Clients use this for catch-up after a WebSocket reconnect; the
WebSocket pushes live deltas.

Implementation: a thin facade over ``EventStore.query`` so the SQL
lives in exactly one place — the SQLAlchemy adapter from Step 3. Same
wire format the WS backlog returns, so clients can switch transports
without re-parsing.
"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.events.event_store import SQLEventStore
from app.infrastructure.db.session import get_session

router = APIRouter()


@router.get("/tasks/{task_id}/events")
async def list_task_events(
    task_id: uuid.UUID,
    since: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=1000),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    store = SQLEventStore(session)
    rows = await store.query(task_id, since=since, limit=limit)
    return {
        "data": [
            {
                "sequence": r.sequence,
                "task_id": r.task_id,
                "run_id": r.run_id,
                "type": r.type,
                "payload": dict(r.payload or {}),
                "occurred_at": r.occurred_at,
            }
            for r in rows
        ],
        "meta": {"since": since, "limit": limit, "count": len(rows)},
    }
