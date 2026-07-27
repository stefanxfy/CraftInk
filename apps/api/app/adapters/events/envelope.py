"""Event envelopes shared between Celery / FastAPI / WebSocket."""
from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TaskEventEnvelope:
    event_id: str
    task_id: str | None
    run_id: str | None
    type: str
    sequence: int
    occurred_at: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class EnvelopeBuilder:
    """Single producer of `TaskEventEnvelope`s.

    The WebSocket transport expects a monotonically increasing `sequence` per
    `task_id`, plus a stable wire-format that the client can JSON-decode.
    """

    def __init__(self, *, clock=datetime.now) -> None:
        self._clock = clock

    def build(
        self,
        *,
        type_: str,
        task_id: uuid.UUID | str | None,
        run_id: uuid.UUID | str | None,
        sequence: int,
        payload: dict[str, Any] | None = None,
    ) -> TaskEventEnvelope:
        ts = self._clock(timezone.utc).isoformat()
        return TaskEventEnvelope(
            event_id=str(uuid.uuid4()),
            task_id=str(task_id) if task_id else None,
            run_id=str(run_id) if run_id else None,
            type=type_,
            sequence=sequence,
            occurred_at=ts,
            payload=payload or {},
        )


_default_builder = EnvelopeBuilder()


def build_envelope(
    type_: str,
    task_id: uuid.UUID | str | None,
    run_id: uuid.UUID | str | None,
    sequence: int,
    payload: dict[str, Any] | None = None,
) -> TaskEventEnvelope:
    return _default_builder.build(
        type_=type_,
        task_id=task_id,
        run_id=run_id,
        sequence=sequence,
        payload=payload,
    )
