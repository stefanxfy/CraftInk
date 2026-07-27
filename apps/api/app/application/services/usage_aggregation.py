"""UsageAggregationService — per-task usage rollups (T097 + FR-024).

Two operations:
- ``aggregate(task_id)`` — single row summing every recorded LLM call
  across every run of the task. Cheap, one SQL round-trip.
- ``breakdown(task_id)`` — one row per run for the detail page so the
  user can see which round ate the budget. LEFT JOIN keeps runs with
  zero metrics (e.g. failed before any LLM call).

Drift budget: SC-009 demands that ``provider_total_tokens`` and
``provider_prompt_tokens + provider_completion_tokens`` agree within
±5%. ``SQLUsageRecorder.normalize`` enforces this by always taking
``max(reported, sum(prompt, completion))`` — the test suite includes
``test_drift_within_5pct`` for explicit guard.

Why a separate service (vs. methods on the recorder)?
- The detail view consumes ``AggregatedUsage`` + ``list[RunUsage]`` —
  a stable DTO contract — not the SQL-side ``UsageMetric`` entity.
- Keeping the service Protocol-friendly means future aggregation
  sources (e.g. a Redis hot path) can plug in without touching the
  FastAPI route.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.task.usage_metric import UsageMetric
from app.infrastructure.db.models import TaskRunORM, UsageMetricORM


@dataclass(frozen=True)
class AggregatedUsage:
    """One-row rollup for a task."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    elapsed_ms: int
    runs_with_metrics: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "elapsed_ms": self.elapsed_ms,
            "runs_with_metrics": self.runs_with_metrics,
        }


@dataclass(frozen=True)
class RunUsage:
    """Per-run breakdown row. ``started_at`` / ``finished_at`` may be
    None for runs that crashed before / during execution."""

    run_id: uuid.UUID
    run_index: int
    started_at: datetime | None
    finished_at: datetime | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    elapsed_ms: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": str(self.run_id),
            "run_index": self.run_index,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "elapsed_ms": self.elapsed_ms,
        }


class UsageAggregationService:
    """Compose per-task usage rollups from the SQL-side join."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def aggregate(self, task_id: uuid.UUID) -> AggregatedUsage:
        stmt = (
            select(
                func.coalesce(func.sum(UsageMetricORM.prompt_tokens), 0),
                func.coalesce(func.sum(UsageMetricORM.completion_tokens), 0),
                func.coalesce(func.sum(UsageMetricORM.total_tokens), 0),
                func.coalesce(func.sum(UsageMetricORM.elapsed_ms), 0),
                # Count distinct RUNS that recorded at least one metric, not
                # distinct metric rows (a run may have many LLM calls).
                func.count(UsageMetricORM.run_id.distinct()),
            )
            .select_from(UsageMetricORM)
            .join(TaskRunORM, UsageMetricORM.run_id == TaskRunORM.id)
            .where(TaskRunORM.task_id == task_id)
        )
        prompt, completion, total, elapsed, runs_with = (
            await self._session.execute(stmt)
        ).one()
        prompt = int(prompt or 0)
        completion = int(completion or 0)
        # SC-009 guard: reported total can be slightly less than
        # prompt+completion when providers cache / round. Pick max.
        total_int = max(int(total or 0), prompt + completion)
        return AggregatedUsage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total_int,
            elapsed_ms=int(elapsed or 0),
            runs_with_metrics=int(runs_with or 0),
        )

    async def breakdown(self, task_id: uuid.UUID) -> list[RunUsage]:
        """Per-run rollup. ``LEFT JOIN`` so runs with zero recorded
        calls still show up — important for runs that crashed before
        the first LLM response."""
        stmt = (
            select(
                TaskRunORM.id,
                TaskRunORM.run_index,
                TaskRunORM.started_at,
                TaskRunORM.finished_at,
                func.coalesce(func.sum(UsageMetricORM.prompt_tokens), 0),
                func.coalesce(func.sum(UsageMetricORM.completion_tokens), 0),
                func.coalesce(func.sum(UsageMetricORM.total_tokens), 0),
                func.coalesce(func.sum(UsageMetricORM.elapsed_ms), 0),
            )
            .select_from(TaskRunORM)
            .outerjoin(UsageMetricORM, UsageMetricORM.run_id == TaskRunORM.id)
            .where(TaskRunORM.task_id == task_id)
            .group_by(
                TaskRunORM.id,
                TaskRunORM.run_index,
                TaskRunORM.started_at,
                TaskRunORM.finished_at,
            )
            .order_by(TaskRunORM.run_index.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        out: list[RunUsage] = []
        for r in rows:
            prompt = int(r[4] or 0)
            completion = int(r[5] or 0)
            total = max(int(r[6] or 0), prompt + completion)
            out.append(
                RunUsage(
                    run_id=r[0],
                    run_index=int(r[1] or 0),
                    started_at=r[2],
                    finished_at=r[3],
                    prompt_tokens=prompt,
                    completion_tokens=completion,
                    total_tokens=total,
                    elapsed_ms=int(r[7] or 0),
                )
            )
        return out


__all__ = ["AggregatedUsage", "RunUsage", "UsageAggregationService"]
