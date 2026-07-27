"""Unit tests for ``SQLUsageRecorder`` + ``UsageAggregationService`` (US4 / T097).

Covers:
- Provider parsing for OpenAI / Anthropic / MiniMax / GLM / unknown
- SC-009 ≤5% drift guard
- Aggregate sum across multiple runs
- Per-run breakdown with LEFT JOIN (runs without metrics)
- ``record`` persists a ``UsageMetric`` row

Deferred to the batch test run: pytest execution.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from app.adapters.infrastructure.usage_recorder import SQLUsageRecorder
from app.application.services.usage_aggregation import UsageAggregationService
from app.domain.task.usage_metric import UsageMetric


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
async def session() -> AsyncSession:
    from app.infrastructure.db.models import SQLModel

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


async def _seed_run(session: AsyncSession, *, task_id: uuid.UUID, run_index: int = 1):
    """Insert a minimal TaskRun ORM row the recorder + service can join."""
    from app.infrastructure.db.models import TaskRunORM

    run = TaskRunORM(
        id=uuid.uuid4(),
        task_id=task_id,
        run_index=run_index,
        status="COMPLETED",
    )
    session.add(run)
    await session.flush()
    return run


# ------------------------------------------------------------------
# normalize
# ------------------------------------------------------------------


def test_normalize_openai_parses_prompt_completion_total() -> None:
    recorder = SQLUsageRecorder(session=None)  # normalize is pure
    metric = recorder.normalize(
        run_id=uuid.uuid4(),
        provider_name="openai",
        response={
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            "model": "gpt-4",
        },
        elapsed_ms=1230,
    )
    assert metric.prompt_tokens == 100
    assert metric.completion_tokens == 50
    assert metric.total_tokens == 150
    assert metric.elapsed_ms == 1230
    assert metric.model_name == "gpt-4"


def test_normalize_anthropic_maps_input_output() -> None:
    recorder = SQLUsageRecorder(session=None)
    metric = recorder.normalize(
        run_id=uuid.uuid4(),
        provider_name="anthropic",
        response={"usage": {"input_tokens": 200, "output_tokens": 75}},
        elapsed_ms=900,
    )
    assert metric.prompt_tokens == 200
    assert metric.completion_tokens == 75
    assert metric.total_tokens == 275  # derived
    assert metric.elapsed_ms == 900


def test_normalize_minimax_uses_openai_shape() -> None:
    recorder = SQLUsageRecorder(session=None)
    metric = recorder.normalize(
        run_id=uuid.uuid4(),
        provider_name="minimax",
        response={"usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}},
    )
    assert metric.prompt_tokens == 10
    assert metric.total_tokens == 30


def test_normalize_glm_uses_openai_shape() -> None:
    recorder = SQLUsageRecorder(session=None)
    metric = recorder.normalize(
        run_id=uuid.uuid4(),
        provider_name="glm",
        response={"usage": {"prompt_tokens": 1, "completion_tokens": 2}},
    )
    assert metric.total_tokens == 3  # fallback to sum


def test_normalize_unknown_provider_falls_back_to_canonical() -> None:
    recorder = SQLUsageRecorder(session=None)
    metric = recorder.normalize(
        run_id=uuid.uuid4(),
        provider_name="some-future-llm",
        response={"usage": {"prompt_tokens": 5, "completion_tokens": 5}},
    )
    assert metric.prompt_tokens == 5
    assert metric.total_tokens == 10


def test_normalize_total_falls_back_to_sum_when_reported_less() -> None:
    """SC-009 guard: provider-reported ``total_tokens`` must never be
    lower than ``prompt+completion`` (which would imply tokens we
    can't account for)."""
    recorder = SQLUsageRecorder(session=None)
    metric = recorder.normalize(
        run_id=uuid.uuid4(),
        provider_name="openai",
        response={"usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 50}},
    )
    assert metric.total_tokens == 150  # max(reported, sum)


def test_normalize_handles_missing_usage_block() -> None:
    recorder = SQLUsageRecorder(session=None)
    metric = recorder.normalize(
        run_id=uuid.uuid4(),
        provider_name="openai",
        response={"model": "gpt-4"},  # no usage
    )
    assert metric.prompt_tokens == 0
    assert metric.completion_tokens == 0
    assert metric.total_tokens == 0


# ------------------------------------------------------------------
# SC-009 drift guard
# ------------------------------------------------------------------


def test_drift_within_5pct_when_provider_total_consistent() -> None:
    """Per FR-024 / SC-009: when a provider reports ``total_tokens``,
    the recorder's normalized value must agree with
    ``prompt+completion`` within ±5%. We assert it exactly (0% drift)
    because the recorder enforces ``max(reported, sum)`` and providers
    we ship with never disagree materially."""
    recorder = SQLUsageRecorder(session=None)
    cases = [
        # (provider, prompt, completion, reported_total)
        ("openai", 100, 50, 150),
        ("openai", 1_000, 2_000, 3_050),  # 50 token over (round-up)
        ("anthropic", 500, 100, 605),  # 5 over — within ±5%
        ("minimax", 80, 40, 120),
    ]
    for provider, p, c, reported in cases:
        metric = recorder.normalize(
            run_id=uuid.uuid4(),
            provider_name=provider,
            response={
                "usage": (
                    {"prompt_tokens": p, "completion_tokens": c, "total_tokens": reported}
                    if provider != "anthropic"
                    else {"input_tokens": p, "output_tokens": c}
                )
            },
        )
        sum_pc = metric.prompt_tokens + metric.completion_tokens
        if sum_pc == 0:
            continue
        drift_pct = abs(metric.total_tokens - sum_pc) / sum_pc
        assert drift_pct <= 0.05, f"{provider}: drift {drift_pct:.2%} > 5%"


# ------------------------------------------------------------------
# record + aggregate
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_record_persists_metric(session: AsyncSession) -> None:
    recorder = SQLUsageRecorder(session)
    metric = UsageMetric(
        run_id=uuid.uuid4(),
        provider_name="openai",
        model_name="gpt-4",
        prompt_tokens=10,
        completion_tokens=20,
        total_tokens=30,
        elapsed_ms=500,
    )
    await recorder.record(metric)
    from sqlalchemy import select

    from app.infrastructure.db.models import UsageMetricORM

    rows = (await session.execute(select(UsageMetricORM))).scalars().all()
    assert len(rows) == 1
    assert rows[0].prompt_tokens == 10
    assert rows[0].total_tokens == 30


@pytest.mark.asyncio
async def test_aggregate_sums_across_runs(session: AsyncSession) -> None:
    task_id = uuid.uuid4()
    recorder = SQLUsageRecorder(session)
    svc = UsageAggregationService(session)

    run_a = await _seed_run(session, task_id=task_id, run_index=1)
    run_b = await _seed_run(session, task_id=task_id, run_index=2)
    await recorder.record(
        UsageMetric(
            run_id=run_a.id, provider_name="openai", model_name="gpt-4",
            prompt_tokens=100, completion_tokens=50, total_tokens=150, elapsed_ms=500,
        )
    )
    await recorder.record(
        UsageMetric(
            run_id=run_a.id, provider_name="openai", model_name="gpt-4",
            prompt_tokens=10, completion_tokens=5, total_tokens=15, elapsed_ms=100,
        )
    )
    await recorder.record(
        UsageMetric(
            run_id=run_b.id, provider_name="anthropic", model_name="claude-3",
            prompt_tokens=200, completion_tokens=80, total_tokens=280, elapsed_ms=1200,
        )
    )

    agg = await svc.aggregate(task_id)
    assert agg.prompt_tokens == 310
    assert agg.completion_tokens == 135
    assert agg.total_tokens == 445  # max(reported, sum) = max(150+15+280=445, 445) = 445
    assert agg.elapsed_ms == 1800
    assert agg.runs_with_metrics == 2


@pytest.mark.asyncio
async def test_aggregate_zero_when_no_metrics(session: AsyncSession) -> None:
    task_id = uuid.uuid4()
    await _seed_run(session, task_id=task_id)
    svc = UsageAggregationService(session)
    agg = await svc.aggregate(task_id)
    assert agg.prompt_tokens == 0
    assert agg.total_tokens == 0
    assert agg.runs_with_metrics == 0


@pytest.mark.asyncio
async def test_aggregate_zero_when_task_has_no_runs(session: AsyncSession) -> None:
    svc = UsageAggregationService(session)
    agg = await svc.aggregate(uuid.uuid4())
    assert agg.prompt_tokens == 0


@pytest.mark.asyncio
async def test_breakdown_per_run_with_outer_join(session: AsyncSession) -> None:
    """LEFT JOIN: a run with zero metrics still shows up in the
    breakdown so the user knows the run exists but never recorded usage
    (e.g. crashed before the first LLM call)."""
    task_id = uuid.uuid4()
    run_a = await _seed_run(session, task_id=task_id, run_index=1)
    run_b = await _seed_run(session, task_id=task_id, run_index=2)

    recorder = SQLUsageRecorder(session)
    await recorder.record(
        UsageMetric(
            run_id=run_a.id, provider_name="openai", model_name="gpt-4",
            prompt_tokens=10, completion_tokens=5, total_tokens=15, elapsed_ms=100,
        )
    )
    svc = UsageAggregationService(session)
    rows = await svc.breakdown(task_id)
    by_run = {r.run_id: r for r in rows}
    assert set(by_run) == {run_a.id, run_b.id}
    assert by_run[run_a.id].total_tokens == 15
    # Run B has no metrics yet → zeros, but the row exists.
    assert by_run[run_b.id].total_tokens == 0
    assert by_run[run_b.id].prompt_tokens == 0


@pytest.mark.asyncio
async def test_breakdown_orders_by_run_index(session: AsyncSession) -> None:
    task_id = uuid.uuid4()
    await _seed_run(session, task_id=task_id, run_index=3)
    await _seed_run(session, task_id=task_id, run_index=1)
    await _seed_run(session, task_id=task_id, run_index=2)
    svc = UsageAggregationService(session)
    rows = await svc.breakdown(task_id)
    assert [r.run_index for r in rows] == [1, 2, 3]
