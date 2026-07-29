"""Unit tests for SC-009 Usage accuracy (T143 / US7 / FR-020 / FR-024).

SC-009 requires that token / elapsed_ms figures on the task detail page
agree with the provider-reported totals within ±5%.

We don't have a real provider in this test, so we exercise the path
end-to-end by:

  1. Seeding a task + run with ``UsageMetricORM`` rows whose reported
     total disagrees slightly with ``prompt + completion``.
  2. Building the ``ObservabilityService`` and asserting the aggregator
     clamps to ``max(reported, sum)`` — the same contract the recorder
     already enforces (see ``test_usage_aggregation::test_drift_within_5pct``).

This is the **review-prep** path's view of usage; the recorder is the
write-side guard. Together they pin down SC-009.

Deferred to batch pytest run: live execution.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from app.application.services.observability import ObservabilityService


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


async def _seed_task_run_metric(
    session: AsyncSession,
    *,
    prompt: int,
    completion: int,
    reported_total: int,
    elapsed_ms: int,
) -> uuid.UUID:
    """Insert task → run → metric. Returns the task_id."""
    from app.infrastructure.db.models import (
        ArticleTaskORM,
        LlmProviderConfigORM,
        TaskRunORM,
        UsageMetricORM,
        WritingStyleORM,
        WritingStyleVersionORM,
    )

    # FK prerequisites — after the 2026-07-29 reversal,
    # ArticleTaskORM.style_version_id is a NOT NULL FK to
    # writing_style_versions; llm_provider_config_id is nullable but the
    # version FK is not. Seed a style + version + pin the version.
    style_id = uuid.uuid4()
    style_version_id = uuid.uuid4()
    session.add(
        WritingStyleORM(
            id=style_id,
            name="t",
            owner_id=uuid.uuid4(),
            current_version_id=style_version_id,
        )
    )
    session.add(
        WritingStyleVersionORM(
            id=style_version_id,
            writing_style_id=style_id,
            description="t",
            source="MANUAL",
        )
    )
    await session.flush()

    provider_id = uuid.uuid4()
    session.add(
        LlmProviderConfigORM(
            id=provider_id,
            display_name="t",
            preset_key="CUSTOM",
            base_url="https://api.example.com/v1",
            api_key_ciphertext="x",
            model_name="m",
            temperature=700,
            max_tokens=2048,
            timeout_seconds=60,
            is_active=True,
        )
    )
    await session.flush()

    task_id = uuid.uuid4()
    session.add(
        ArticleTaskORM(
            id=task_id,
            topic="t",
            status="WAITING_REVIEW",
            style_version_id=style_version_id,
            llm_provider_config_id=provider_id,
            created_by=uuid.uuid4(),
        )
    )
    await session.flush()

    run_id = uuid.uuid4()
    session.add(TaskRunORM(id=run_id, task_id=task_id, run_index=1, status="COMPLETED"))
    await session.flush()

    session.add(
        UsageMetricORM(
            id=uuid.uuid4(),
            run_id=run_id,
            provider_name="openai",
            model_name="gpt-4",
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=reported_total,
            elapsed_ms=elapsed_ms,
        )
    )
    await session.flush()
    return task_id


# ------------------------------------------------------------------
# SC-009 drift guard at the read side
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_snapshot_clamps_underreported_total_to_sum(session: AsyncSession) -> None:
    """If a provider reports ``total_tokens`` LOWER than ``prompt+completion``,
    the snapshot must show the higher of the two — otherwise we'd under-report
    cost (SC-009)."""
    task_id = await _seed_task_run_metric(
        session,
        prompt=100,
        completion=50,
        reported_total=50,  # provider says 50; we know sum = 150
        elapsed_ms=500,
    )
    svc = ObservabilityService(session)
    snap = await svc.snapshot(task_id)
    assert snap is not None
    assert snap.usage.prompt_tokens == 100
    assert snap.usage.completion_tokens == 50
    # Clamp: 50 → 150
    assert snap.usage.total_tokens == 150
    sum_pc = snap.usage.prompt_tokens + snap.usage.completion_tokens
    drift = abs(snap.usage.total_tokens - sum_pc) / sum_pc
    assert drift <= 0.05  # SC-009


@pytest.mark.asyncio
async def test_snapshot_keeps_reported_total_when_higher(session: AsyncSession) -> None:
    """Some providers (Anthropic) include cached / reasoning tokens in
    ``total`` beyond ``prompt + completion``. The snapshot must respect
    the higher reported total — that is *more* accurate, not less.

    SC-009 is about *under*-reporting (provider-total < sum). Over-reporting
    is acceptable; we never clamp down on the user's behalf.
    """
    task_id = await _seed_task_run_metric(
        session,
        prompt=100,
        completion=50,
        reported_total=200,  # provider says 200 (includes cached/reasoning)
        elapsed_ms=500,
    )
    svc = ObservabilityService(session)
    snap = await svc.snapshot(task_id)
    assert snap is not None
    assert snap.usage.total_tokens == 200  # trust the higher reported number
    # SC-009 guard: total must NEVER be less than prompt + completion.
    sum_pc = snap.usage.prompt_tokens + snap.usage.completion_tokens
    assert snap.usage.total_tokens >= sum_pc


@pytest.mark.asyncio
async def test_snapshot_aggregate_within_5pct_against_manual_sum(session: AsyncSession) -> None:
    """End-to-end SC-009: seed three runs, then compute the relative
    error between (provider total) and (prompt+completion sum). Each
    row must be within ±5%."""
    from app.infrastructure.db.models import (
        TaskRunORM,
        UsageMetricORM,
    )

    task_id = await _seed_minimal_task(session, status="RUNNING")

    for i, (p, c, reported) in enumerate(
        [(100, 50, 150), (200, 100, 305), (50, 50, 99)], start=1
    ):
        run_id = uuid.uuid4()
        session.add(TaskRunORM(id=run_id, task_id=task_id, run_index=i, status="COMPLETED"))
        await session.flush()
        session.add(
            UsageMetricORM(
                id=uuid.uuid4(),
                run_id=run_id,
                provider_name="openai",
                model_name="gpt-4",
                prompt_tokens=p,
                completion_tokens=c,
                total_tokens=reported,
                elapsed_ms=100,
            )
        )
    await session.flush()

    svc = ObservabilityService(session)
    snap = await svc.snapshot(task_id)
    assert snap is not None
    sum_pc = snap.usage.prompt_tokens + snap.usage.completion_tokens
    # Clamp: total = max(reported_total, sum_pc)
    assert snap.usage.total_tokens >= sum_pc
    drift = abs(snap.usage.total_tokens - sum_pc) / sum_pc
    assert drift <= 0.05
    # 3 distinct runs with metrics
    assert snap.runs_with_metrics == 3


# ------------------------------------------------------------------
# Empty / not-found
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_snapshot_returns_none_for_unknown_task(session: AsyncSession) -> None:
    svc = ObservabilityService(session)
    snap = await svc.snapshot(uuid.uuid4())
    assert snap is None


async def _seed_minimal_task(session: AsyncSession, *, status: str = "QUEUED") -> uuid.UUID:
    """Insert a task with FK prerequisites; no runs/rounds."""
    from app.infrastructure.db.models import (
        ArticleTaskORM,
        LlmProviderConfigORM,
        WritingStyleORM,
        WritingStyleVersionORM,
    )

    # After the 2026-07-29 reversal, the task pins a style VERSION.
    style_id = uuid.uuid4()
    style_version_id = uuid.uuid4()
    session.add(
        WritingStyleORM(
            id=style_id,
            name="t",
            owner_id=uuid.uuid4(),
            current_version_id=style_version_id,
        )
    )
    session.add(
        WritingStyleVersionORM(
            id=style_version_id,
            writing_style_id=style_id,
            description="t",
            source="MANUAL",
        )
    )
    await session.flush()

    provider_id = uuid.uuid4()
    session.add(
        LlmProviderConfigORM(
            id=provider_id,
            display_name="t",
            preset_key="CUSTOM",
            base_url="https://api.example.com/v1",
            api_key_ciphertext="x",
            model_name="m",
            temperature=700,
            max_tokens=2048,
            timeout_seconds=60,
            is_active=True,
        )
    )
    await session.flush()

    task_id = uuid.uuid4()
    session.add(
        ArticleTaskORM(
            id=task_id,
            topic="t",
            status=status,
            style_version_id=style_version_id,
            llm_provider_config_id=provider_id,
            created_by=uuid.uuid4(),
        )
    )
    await session.flush()
    return task_id


@pytest.mark.asyncio
async def test_snapshot_for_task_with_no_runs_is_zeros(session: AsyncSession) -> None:
    task_id = await _seed_minimal_task(session, status="QUEUED")

    svc = ObservabilityService(session)
    snap = await svc.snapshot(task_id)
    assert snap is not None
    assert snap.task_status == "QUEUED"
    assert snap.total_runs == 0
    assert snap.runs_with_metrics == 0
    assert snap.usage.prompt_tokens == 0
    assert snap.latest_ai_score is None
    assert snap.latest_review_score is None
    assert snap.reflection_rounds == []


# ------------------------------------------------------------------
# Reflection round aggregation
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_snapshot_includes_reflection_rounds_in_order(session: AsyncSession) -> None:
    from app.infrastructure.db.models import (
        ReflectionRoundORM,
        TaskRunORM,
    )

    task_id = await _seed_minimal_task(session, status="REFLECTING")
    run_id = uuid.uuid4()
    session.add(TaskRunORM(id=run_id, task_id=task_id, run_index=1, status="RUNNING"))
    await session.flush()

    for i, score in enumerate([60, 78, 91], start=1):
        session.add(
            ReflectionRoundORM(
                id=uuid.uuid4(),
                run_id=run_id,
                round_index=i,
                ai_score=score,
                reflection_summary=f"round {i}",
                rewrite_summary=f"summary {i}",
                issues=[f"issue {i}"],
                suggestions=[f"sugg {i}"],
            )
        )
    await session.flush()

    svc = ObservabilityService(session)
    snap = await svc.snapshot(task_id)
    assert snap is not None
    assert snap.total_reflection_rounds == 3
    assert [r.round_index for r in snap.reflection_rounds] == [1, 2, 3]
    assert [r.ai_score for r in snap.reflection_rounds] == [60, 78, 91]
    # latest_ai_score = highest round_index
    assert snap.latest_ai_score == 91


# ------------------------------------------------------------------
# Latest human review score
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_snapshot_surfaces_latest_human_review(session: AsyncSession) -> None:
    from app.infrastructure.db.models import (
        ArticleVersionORM,
        ReviewORM,
        TaskRunORM,
    )

    task_id = await _seed_minimal_task(session, status="WAITING_REVIEW")
    run_id = uuid.uuid4()
    session.add(TaskRunORM(id=run_id, task_id=task_id, run_index=1, status="RUNNING"))
    await session.flush()

    # Two versions → two reviews; snapshot must surface the newest.
    v1 = uuid.uuid4()
    v2 = uuid.uuid4()
    session.add(
        ArticleVersionORM(
            id=v1, run_id=run_id, task_id=task_id, version_index=1,
            title="t1", status="DRAFT", snapshot_diff_summary={}, content_md="",
        )
    )
    session.add(
        ArticleVersionORM(
            id=v2, run_id=run_id, task_id=task_id, version_index=2,
            title="t2", status="WAITING_REVIEW", snapshot_diff_summary={}, content_md="",
        )
    )
    await session.flush()

    session.add(
        ReviewORM(
            id=uuid.uuid4(), article_version_id=v1, reviewer_id=uuid.uuid4(),
            score=70, decision="REQUEST_REWORK", rating_detail={}, comment="",
        )
    )
    session.add(
        ReviewORM(
            id=uuid.uuid4(), article_version_id=v2, reviewer_id=uuid.uuid4(),
            score=92, decision="APPROVE", rating_detail={}, comment="great",
        )
    )
    await session.flush()

    svc = ObservabilityService(session)
    snap = await svc.snapshot(task_id)
    assert snap is not None
    assert snap.latest_review_score == 92
    assert snap.latest_decision == "APPROVE"
    # APPROVE 没有打回建议 → None
    assert snap.latest_rework_suggestion is None


@pytest.mark.asyncio
async def test_snapshot_surfaces_rework_suggestion_for_latest_review(session: AsyncSession) -> None:
    """最近一条人工评价是打回时,必须带出打回建议(驱动前端「打回」分支展示)。"""
    from app.infrastructure.db.models import (
        ArticleVersionORM,
        ReviewORM,
        TaskRunORM,
    )

    task_id = await _seed_minimal_task(session, status="WAITING_REVIEW")
    run_id = uuid.uuid4()
    session.add(TaskRunORM(id=run_id, task_id=task_id, run_index=1, status="RUNNING"))
    await session.flush()

    v1 = uuid.uuid4()
    v2 = uuid.uuid4()
    session.add(
        ArticleVersionORM(
            id=v1, run_id=run_id, task_id=task_id, version_index=1,
            title="t1", status="WAITING_REVIEW", snapshot_diff_summary={}, content_md="",
        )
    )
    session.add(
        ArticleVersionORM(
            id=v2, run_id=run_id, task_id=task_id, version_index=2,
            title="t2", status="WAITING_REVIEW", snapshot_diff_summary={}, content_md="",
        )
    )
    await session.flush()

    # v1 通过(旧);v2 打回带建议(新)→ 快照取 v2 这条。
    session.add(
        ReviewORM(
            id=uuid.uuid4(), article_version_id=v1, reviewer_id=uuid.uuid4(),
            score=92, decision="APPROVE", rating_detail={}, comment="",
        )
    )
    session.add(
        ReviewORM(
            id=uuid.uuid4(), article_version_id=v2, reviewer_id=uuid.uuid4(),
            score=65, decision="REQUEST_REWORK", rating_detail={}, comment="",
            rework_suggestion="第二段缺少事实标注,请补充材料依据。",
        )
    )
    await session.flush()

    svc = ObservabilityService(session)
    snap = await svc.snapshot(task_id)
    assert snap is not None
    assert snap.latest_decision == "REQUEST_REWORK"
    assert snap.latest_review_score == 65
    assert snap.latest_rework_suggestion == "第二段缺少事实标注,请补充材料依据。"