"""ResumeTaskService — T121 / SC-005.

Thin application-layer wrapper around ``draft_only.resume_draft_only``.
The service exists so HTTP / CLI entry points depend on a stable
application-service Protocol and the infra layer (``state_graph``,
``checkpoint``) stays swappable.

The graph's PostgresSaver is keyed by ``thread_id = str(run_id)``. A
restarted worker calls ``resume(run_id)``; LangGraph loads the last
checkpoint and continues from there (FR-005 SC-005: restart resumes
within 30s).
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any, Protocol

from app.infrastructure.langgraph.draft_only import resume_draft_only


class ResumeTaskServiceProtocol(Protocol):
    async def resume(self, run_id: uuid.UUID) -> dict[str, Any]: ...


class ResumeTaskService:
    """Default implementation — delegates to the sync graph resume
    helper. Sync because the underlying LangGraph runner is sync-friendly
    (Celery prefork has no loop)."""

    async def resume(self, run_id: uuid.UUID) -> dict[str, Any]:
        # The graph helper is sync (asyncio.run inside). Run it inline so
        # the service stays awaitable for callers that compose it.
        return await asyncio.to_thread(resume_draft_only, run_id)


__all__ = ["ResumeTaskService", "ResumeTaskServiceProtocol"]