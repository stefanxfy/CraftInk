"""SQLUsageRecorder — adapter for the ``UsageRecorder`` port (T097 + FR-024).

Persists one ``usage_metrics`` row per LLM call and normalizes provider
responses (OpenAI / Anthropic / MiniMax / GLM) into our canonical
``UsageMetric`` shape.

Why a dedicated adapter (vs. a method on the repository)?
- Provider parsing logic is non-trivial and benefits from unit tests
  in isolation from the persistence layer.
- The recorder can later swap to a streaming sink (Kafka / Redis
  Streams) without touching the ``UsageRecorder`` Protocol callers.

``aggregate_for_task`` uses a single JOIN against ``task_runs`` so the
sum stays server-side. We deliberately do NOT aggregate in Python —
the SQL plan is indexable on ``run_id`` and matches what the
``task_runs.task_id`` FK + composite index already support.
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.task.usage_metric import UsageMetric
from app.infrastructure.db.models import TaskRunORM, UsageMetricORM


# Provider dialects supported out of the box. The map is intentionally
# tiny — a future addition only requires a 5-line branch here, not a
# rewrite of the recorder.
_OPENAI_SHAPED = frozenset({"openai", "minimax", "glm", "custom"})


def _coerce_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return default


class SQLUsageRecorder:
    """SQLAlchemy-implemented ``UsageRecorder``. Bound to a per-request
    ``AsyncSession`` so the row participates in the caller's transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # record
    # ------------------------------------------------------------------

    async def record(self, metric: UsageMetric) -> None:
        orm = UsageMetricORM(
            id=metric.id,
            run_id=metric.run_id,
            provider_name=metric.provider_name or "unknown",
            model_name=metric.model_name or "",
            prompt_tokens=metric.prompt_tokens,
            completion_tokens=metric.completion_tokens,
            total_tokens=metric.total_tokens,
            elapsed_ms=metric.elapsed_ms,
            extra_json=dict(metric.extra or {}),
        )
        self._session.add(orm)
        await self._session.flush()

    # ------------------------------------------------------------------
    # normalize
    # ------------------------------------------------------------------

    def normalize(
        self,
        *,
        run_id: uuid.UUID,
        provider_name: str,
        response: dict[str, Any],
        elapsed_ms: int = 0,
        model_name: str = "",
    ) -> UsageMetric:
        """Parse a provider response dict into a canonical ``UsageMetric``.

        The returned metric is **not persisted** — callers wire
        ``record(...)`` after any additional enrichment (e.g. elapsed
        timing measured by the worker, not the provider)."""
        provider = (provider_name or "openai").lower()
        usage = (response or {}).get("usage") or {}

        if provider == "anthropic":
            prompt = _coerce_int(usage.get("input_tokens"))
            completion = _coerce_int(usage.get("output_tokens"))
        elif provider in _OPENAI_SHAPED:
            prompt = _coerce_int(usage.get("prompt_tokens"))
            completion = _coerce_int(usage.get("completion_tokens"))
        else:
            # Unknown provider: try canonical keys, then fall back to
            # common aliases. Never silently treat as zero — at minimum
            # we want a row to land so the breakdown page doesn't lie.
            prompt = _coerce_int(
                usage.get("prompt_tokens") or usage.get("input_tokens")
            )
            completion = _coerce_int(
                usage.get("completion_tokens") or usage.get("output_tokens")
            )

        # total_tokens: provider-supplied wins when present and sane;
        # otherwise fall back to sum (FR-024 / SC-009 ≤5% drift).
        reported_total = _coerce_int(usage.get("total_tokens"))
        derived_total = prompt + completion
        total = reported_total if reported_total >= derived_total else derived_total

        resolved_model = (
            model_name
            or str(response.get("model") or "")
            or "unknown"
        )
        finish_reason = response.get("finish_reason") or response.get("stop_reason")

        return UsageMetric(
            run_id=run_id,
            provider_name=provider,
            model_name=resolved_model,
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
            elapsed_ms=max(0, int(elapsed_ms or 0)),
            extra={"finish_reason": finish_reason} if finish_reason else {},
        )

    # ------------------------------------------------------------------
    # aggregate_for_task
    # ------------------------------------------------------------------

    async def aggregate_for_task(self, task_id: uuid.UUID) -> UsageMetric:
        """Sum usage across every run of a task. Returns a zero-filled
        ``UsageMetric`` when the task has no recorded calls yet."""
        stmt = (
            select(
                func.coalesce(func.sum(UsageMetricORM.prompt_tokens), 0),
                func.coalesce(func.sum(UsageMetricORM.completion_tokens), 0),
                func.coalesce(func.sum(UsageMetricORM.total_tokens), 0),
                func.coalesce(func.sum(UsageMetricORM.elapsed_ms), 0),
            )
            .select_from(UsageMetricORM)
            .join(TaskRunORM, UsageMetricORM.run_id == TaskRunORM.id)
            .where(TaskRunORM.task_id == task_id)
        )
        row = (await self._session.execute(stmt)).one()
        prompt, completion, total, elapsed = (
            int(row[0] or 0),
            int(row[1] or 0),
            int(row[2] or 0),
            int(row[3] or 0),
        )
        return UsageMetric(
            # The aggregated metric is owned by the task, not any
            # individual run — synthesize a stable id so callers can
            # stash/cache it if needed.
            id=uuid.uuid4(),
            run_id=task_id,  # aggregated bucket — re-using task_id avoids a NULL FK
            provider_name="aggregate",
            model_name="",
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=max(total, prompt + completion),
            elapsed_ms=elapsed,
            extra={"scope": "task"},
        )


__all__ = ["SQLUsageRecorder"]
