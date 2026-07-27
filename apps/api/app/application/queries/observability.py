"""GetObservabilityQuery — wraps :class:`ObservabilityService` (T146 / US7).

A thin query object so the route layer does not reach into the service
directly. This mirrors the pattern used by ``GetTaskDetailQuery`` and
keeps the orchestration layer transport-agnostic (could be served by a
WebSocket frame later).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Optional

from app.application.services.observability import ObservabilitySnapshot


@dataclass
class GetObservabilityQuery:
    task_id: uuid.UUID


class GetObservabilityHandler:
    def __init__(self, observability_service) -> None:
        self._service = observability_service

    async def handle(self, query: GetObservabilityQuery) -> Optional[ObservabilitySnapshot]:
        return await self._service.snapshot(query.task_id)


__all__ = ["GetObservabilityQuery", "GetObservabilityHandler"]