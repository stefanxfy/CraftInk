"""ObservabilitySnapshot — single-page task summary (T145 / US7 / FR-020).

Aggregates everything the review-prep page needs into one DTO so the
front end can render ``ReviewOverview`` with a single round-trip:

  - aggregate token / latency usage across every run
  - per-run breakdown (so the user can see which round ate the budget)
  - reflection history (rounds × ai_score × reflection_summary)
  - latest article version status + AI self-eval
  - pending review info if any (so the UI can prompt for a score)

Why a service instead of doing this in the route handler?
- Keeps SQL out of the HTTP layer.
- Lets the same snapshot be reused by the WebSocket bridge when an
  ``OBSERVABILITY_DELTA`` event is fired (planned; not implemented here).
- Re-uses :class:`UsageAggregationService` so the SC-009 drift guard is
  applied in exactly one place.

Edge cases:
- Task with zero runs ⇒ zeros across the board; ``runs=0``.
- Run with no reflection rounds ⇒ empty ``reflection_rounds``; AI self-eval
  is surfaced as ``None`` rather than 0 (zero is a valid score).
- Run that crashed mid-flight ⇒ ``started_at`` populated,
  ``finished_at`` ``None``, ``runs_with_metrics`` does NOT include the
  crashed run (per the LEFT JOIN contract).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.services.usage_aggregation import (
    AggregatedUsage,
    RunUsage,
    UsageAggregationService,
)
from app.infrastructure.db.models import (
    ArticleVersionORM,
    ReflectionRoundORM,
    ReviewORM,
    TaskRunORM,
)


@dataclass(frozen=True)
class ReflectionEntry:
    """One row of the reflection timeline (per round)."""

    round_id: uuid.UUID
    round_index: int
    ai_score: Optional[int]
    reflection_summary: str
    rewrite_summary: str
    issues: list[str]
    suggestions: list[str]
    created_at: datetime

    def as_dict(self) -> dict[str, Any]:
        return {
            "round_id": str(self.round_id),
            "round_index": self.round_index,
            "ai_score": self.ai_score,
            "reflection_summary": self.reflection_summary,
            "rewrite_summary": self.rewrite_summary,
            "issues": list(self.issues),
            "suggestions": list(self.suggestions),
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class ObservabilitySnapshot:
    """The single DTO returned by :class:`GetObservabilityQuery`."""

    task_id: uuid.UUID
    task_status: str
    total_runs: int
    runs_with_metrics: int
    total_reflection_rounds: int
    latest_ai_score: Optional[int]
    latest_review_score: Optional[int]
    latest_decision: Optional[str]
    latest_rework_suggestion: Optional[str]
    usage: AggregatedUsage
    runs: list[RunUsage]
    reflection_rounds: list[ReflectionEntry] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": str(self.task_id),
            "task_status": self.task_status,
            "total_runs": self.total_runs,
            "runs_with_metrics": self.runs_with_metrics,
            "total_reflection_rounds": self.total_reflection_rounds,
            "latest_ai_score": self.latest_ai_score,
            "latest_review_score": self.latest_review_score,
            "latest_decision": self.latest_decision,
            "latest_rework_suggestion": self.latest_rework_suggestion,
            "usage": self.usage.as_dict(),
            "runs": [r.as_dict() for r in self.runs],
            "reflection_rounds": [r.as_dict() for r in self.reflection_rounds],
        }


class ObservabilityService:
    """One-stop aggregate for the task-detail page (T145)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._usage = UsageAggregationService(session)

    async def snapshot(self, task_id: uuid.UUID) -> Optional[ObservabilitySnapshot]:
        """Build the snapshot. Returns ``None`` if the task does not exist."""

        # 1. existence check — keep the response shape stable even when
        # the task was deleted concurrently (returns None rather than 500).
        task_status = await self._lookup_task_status(task_id)
        if task_status is None:
            return None

        # 2. usage aggregate (existing service)
        usage = await self._usage.aggregate(task_id)
        runs = await self._usage.breakdown(task_id)

        # 3. reflection history
        reflection_stmt = (
            select(ReflectionRoundORM)
            .join(TaskRunORM, ReflectionRoundORM.run_id == TaskRunORM.id)
            .where(TaskRunORM.task_id == task_id)
            .order_by(ReflectionRoundORM.round_index.asc())
        )
        reflection_rows = (await self._session.execute(reflection_stmt)).scalars().all()
        reflection_rounds = [
            ReflectionEntry(
                round_id=r.id,
                round_index=r.round_index,
                ai_score=r.ai_score,
                reflection_summary=r.reflection_summary or "",
                rewrite_summary=r.rewrite_summary or "",
                issues=list(r.issues or []),
                suggestions=list(r.suggestions or []),
                created_at=r.created_at,
            )
            for r in reflection_rows
        ]

        # 4. latest AI score = max(round_index)'s ai_score
        latest_ai_score = reflection_rounds[-1].ai_score if reflection_rounds else None

        # 5. latest human review score / decision (across all versions)
        review_stmt = (
            select(ReviewORM, ArticleVersionORM)
            .join(ArticleVersionORM, ReviewORM.article_version_id == ArticleVersionORM.id)
            .where(ArticleVersionORM.task_id == task_id)
            .order_by(ReviewORM.created_at.desc())
            .limit(1)
        )
        review_pair = (await self._session.execute(review_stmt)).first()
        latest_review_score: Optional[int] = None
        latest_decision: Optional[str] = None
        latest_rework_suggestion: Optional[str] = None
        if review_pair is not None:
            review = review_pair[0]
            latest_review_score = review.score
            latest_decision = review.decision
            latest_rework_suggestion = review.rework_suggestion

        return ObservabilitySnapshot(
            task_id=task_id,
            task_status=task_status,
            total_runs=len(runs),
            runs_with_metrics=usage.runs_with_metrics,
            total_reflection_rounds=len(reflection_rounds),
            latest_ai_score=latest_ai_score,
            latest_review_score=latest_review_score,
            latest_decision=latest_decision,
            latest_rework_suggestion=latest_rework_suggestion,
            usage=usage,
            runs=runs,
            reflection_rounds=reflection_rounds,
        )

    async def _lookup_task_status(self, task_id: uuid.UUID) -> Optional[str]:
        """Best-effort task lookup; returns ``None`` if no row or column."""
        from app.infrastructure.db.models import ArticleTaskORM

        row = (
            await self._session.execute(
                select(ArticleTaskORM).where(ArticleTaskORM.id == task_id).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return getattr(row, "status", None)


__all__ = ["ObservabilitySnapshot", "ObservabilityService", "ReflectionEntry"]