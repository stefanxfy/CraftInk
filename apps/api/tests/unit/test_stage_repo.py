"""Unit tests for TaskRunStageRepositoryImpl (2026-07 stage timeline).

Exercises add / get_by_key / list_for_run / update (the RUNNING → COMPLETED
two-phase write) against real SQLite in-memory. The CoT round-trip
(reasoning_content verbatim) is explicitly asserted — single-user project,
no redaction on this path.
"""
from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.adapters.persistence.task_repository import TaskRunStageRepositoryImpl
from app.domain.task.stage import TaskRunStage


@pytest.fixture
async def session():
    from app.infrastructure.db.models import SQLModel

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


@pytest.mark.asyncio
async def test_add_and_get_by_key(session):
    repo = TaskRunStageRepositoryImpl(session)
    stage = TaskRunStage(
        run_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        stage_key="DRAFT",
        stage_type="DRAFT",
        status="RUNNING",
        started_at=_now(),
    )
    await repo.add(stage)
    await session.commit()

    fetched = await repo.get_by_key(stage.run_id, stage.stage_key)
    assert fetched is not None
    assert fetched.id == stage.id
    assert fetched.stage_type == "DRAFT"
    assert fetched.status == "RUNNING"


@pytest.mark.asyncio
async def test_list_for_run_orders_by_created_at(session):
    repo = TaskRunStageRepositoryImpl(session)
    run_id = uuid.uuid4()
    task_id = uuid.uuid4()
    base = datetime.datetime(2026, 7, 24, tzinfo=datetime.timezone.utc)
    draft = TaskRunStage(
        run_id=run_id, task_id=task_id, stage_key="DRAFT",
        stage_type="DRAFT", status="COMPLETED", created_at=base,
    )
    reflect = TaskRunStage(
        run_id=run_id, task_id=task_id, stage_key="REFLECT_1",
        stage_type="REFLECT", status="COMPLETED", round_index=1,
        created_at=base + datetime.timedelta(seconds=1),
    )
    rewrite = TaskRunStage(
        run_id=run_id, task_id=task_id, stage_key="REWRITE_1",
        stage_type="REWRITE", status="COMPLETED", round_index=1,
        created_at=base + datetime.timedelta(seconds=2),
    )
    await repo.add(draft)
    await repo.add(reflect)
    await repo.add(rewrite)
    await session.commit()

    rows = await repo.list_for_run(run_id)
    assert [r.stage_key for r in rows] == ["DRAFT", "REFLECT_1", "REWRITE_1"]


@pytest.mark.asyncio
async def test_update_running_to_completed_preserves_cot(session):
    """The whole point: the model's CoT round-trips verbatim, no redaction."""
    repo = TaskRunStageRepositoryImpl(session)
    stage = TaskRunStage(
        run_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        stage_key="REFLECT_1",
        stage_type="REFLECT",
        status="RUNNING",
        round_index=1,
        started_at=_now(),
    )
    await repo.add(stage)
    await session.commit()

    cot = "<think>这里是模型的原始推理，不应被脱敏</think>"
    stage.complete(
        reasoning_content=cot,
        result_summary={"ai_score": 85, "issues": ["论据不足"]},
        reflection_round_id=uuid.uuid4(),
        elapsed_ms=1234,
    )
    await repo.update(stage)
    await session.commit()

    fetched = await repo.get_by_key(stage.run_id, stage.stage_key)
    assert fetched is not None
    assert fetched.status == "COMPLETED"
    assert fetched.reasoning_content == cot  # verbatim — no redaction
    assert fetched.result_summary == {"ai_score": 85, "issues": ["论据不足"]}
    assert fetched.elapsed_ms == 1234
    assert fetched.reflection_round_id is not None


@pytest.mark.asyncio
async def test_get_by_key_miss_returns_none(session):
    repo = TaskRunStageRepositoryImpl(session)
    assert await repo.get_by_key(uuid.uuid4(), "DRAFT") is None


@pytest.mark.asyncio
async def test_complete_usage_persists_token_columns(session):
    """complete(usage=...) writes the four token columns + elapsed_ms so
    the stage timeline can render token consumption (输入/输出/合计/缓存).
    Round-trips through add → update → get_by_key (stage_from_orm maps
    them back)."""
    repo = TaskRunStageRepositoryImpl(session)
    stage = TaskRunStage(
        run_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        stage_key="DRAFT",
        stage_type="DRAFT",
        status="RUNNING",
        started_at=_now(),
    )
    await repo.add(stage)
    await session.commit()

    stage.complete(
        result_summary={"version_index": 1},
        usage={
            "prompt_tokens": 1234,
            "completion_tokens": 821,
            "total_tokens": 2055,
            "cached_tokens": 617,
            "elapsed_ms": 12300,
        },
    )
    await repo.update(stage)
    await session.commit()

    fetched = await repo.get_by_key(stage.run_id, stage.stage_key)
    assert fetched is not None
    assert fetched.status == "COMPLETED"
    assert fetched.prompt_tokens == 1234
    assert fetched.completion_tokens == 821
    assert fetched.total_tokens == 2055
    assert fetched.cached_tokens == 617
    assert fetched.elapsed_ms == 12300
