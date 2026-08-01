"""Unit tests for the synthetic REVIEWED stage node (2026-07).

``GET /v1/tasks/{id}/runs/{runId}/stages`` appends a synthetic
``stage_type=REVIEWED`` DTO when the run's terminal REVIEW stage has a
version that already received a human review, so the timeline can render
an 「已审核」 node. The REVIEWED row is a pure DTO — never persisted — so
the DB-level ``stage_type`` enum (which only knows DRAFT/REFLECT/REWRITE/
REVIEW) is irrelevant here.

We call the route handler directly against SQLite in-memory (no PG / no
HTTP stack), seeding only the ``task_run_stages`` REVIEW row + the
``reviews`` row — SQLite does not enforce FKs without a PRAGMA, matching
the ``test_stage_repo`` harness.
"""
from __future__ import annotations

import base64
import os
import uuid

# Settings env defaults must land BEFORE any app.* import so the lru_cache
# in settings.py picks them up on first get_settings().
os.environ.setdefault("JWT_SECRET", "test-secret-do-not-use-in-prod")
os.environ.setdefault(
    "API_KEY_ENCRYPTION_KEK",
    base64.b64encode(b"0" * 32).decode("ascii"),
)
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("SYNC_DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("LLM_MODE", "deterministic")

import pytest  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402

from app.adapters.http.routes.tasks import list_run_stages  # noqa: E402
from app.infrastructure.db.models import (  # noqa: E402
    ReviewORM,
    SQLModel,
    TaskRunStageORM,
)


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


async def _seed_run_with_review(
    session: AsyncSession,
    *,
    decision: str,
    score: int,
    rework_suggestion: str | None = None,
    comment: str = "",
):
    """Seed one REVIEW stage (run-terminal, carrying article_version_id) plus
    one ReviewORM on that version. Returns (task_id, run_id)."""
    run_id = uuid.uuid4()
    task_id = uuid.uuid4()
    version_id = uuid.uuid4()
    session.add(
        TaskRunStageORM(
            id=uuid.uuid4(),
            run_id=run_id,
            task_id=task_id,
            stage_key="REVIEW",
            stage_type="REVIEW",
            status="COMPLETED",
            article_version_id=version_id,
        )
    )
    session.add(
        ReviewORM(
            id=uuid.uuid4(),
            article_version_id=version_id,
            reviewer_id=uuid.uuid4(),
            score=score,
            decision=decision,
            comment=comment,
            rating_detail={"factuality": 90, "style_match": 85, "readability": 88},
            rework_suggestion=rework_suggestion,
        )
    )
    await session.commit()
    return task_id, run_id


@pytest.mark.asyncio
async def test_reviewed_node_appended_on_approve(session):
    task_id, run_id = await _seed_run_with_review(
        session, decision="APPROVE", score=92, comment="结构清晰，论据充分。",
    )
    result = await list_run_stages(task_id, run_id, session)
    data = result["data"]
    # The persisted REVIEW stage stays first; the synthetic REVIEWED node
    # is appended after it.
    assert [d["stage_type"] for d in data] == ["REVIEW", "REVIEWED"]

    reviewed = data[-1]
    assert reviewed["stage_key"] == "REVIEWED"
    assert reviewed["status"] == "COMPLETED"
    rs = reviewed["result_summary"]
    assert rs["decision"] == "APPROVE"
    assert rs["score"] == 92
    assert rs["comment"] == "结构清晰，论据充分。"
    assert rs["rating_detail"]["factuality"] == 90
    # An approve carries no rework suggestion.
    assert rs["rework_suggestion"] is None
    # created_at is populated from the review row so the UI can stamp time.
    assert reviewed["created_at"] is not None
    # Synthetic REVIEWED node has no LLM token usage (human review, not a
    # model call) — token fields are null so the UI omits the token chip.
    assert reviewed["prompt_tokens"] is None
    assert reviewed["total_tokens"] is None
    assert reviewed["cached_tokens"] is None


@pytest.mark.asyncio
async def test_reviewed_node_carries_rework_suggestion_on_request_rework(session):
    task_id, run_id = await _seed_run_with_review(
        session,
        decision="REQUEST_REWORK",
        score=55,
        rework_suggestion="第二段缺少事实标注，请补充材料。",
    )
    result = await list_run_stages(task_id, run_id, session)
    reviewed = result["data"][-1]
    rs = reviewed["result_summary"]
    assert rs["decision"] == "REQUEST_REWORK"
    assert rs["score"] == 55
    assert rs["rework_suggestion"] == "第二段缺少事实标注，请补充材料。"


@pytest.mark.asyncio
async def test_no_reviewed_node_when_version_has_no_review(session):
    """A REVIEW stage whose version was never reviewed must NOT synthesize a
    REVIEWED node — the timeline ends at 「待审核」 (the pre-review state)."""
    run_id = uuid.uuid4()
    task_id = uuid.uuid4()
    session.add(
        TaskRunStageORM(
            id=uuid.uuid4(),
            run_id=run_id,
            task_id=task_id,
            stage_key="REVIEW",
            stage_type="REVIEW",
            status="COMPLETED",
            article_version_id=uuid.uuid4(),  # version with no review row
        )
    )
    await session.commit()
    result = await list_run_stages(task_id, run_id, session)
    assert [d["stage_type"] for d in result["data"]] == ["REVIEW"]


@pytest.mark.asyncio
async def test_stage_token_fields_returned(session):
    """list_run_stages surfaces the four token columns on persisted stages
    so the timeline can render token consumption beside the elapsed time."""
    run_id = uuid.uuid4()
    task_id = uuid.uuid4()
    session.add(
        TaskRunStageORM(
            id=uuid.uuid4(),
            run_id=run_id,
            task_id=task_id,
            stage_key="DRAFT",
            stage_type="DRAFT",
            status="COMPLETED",
            prompt_tokens=1234,
            completion_tokens=821,
            total_tokens=2055,
            cached_tokens=617,
            elapsed_ms=12300,
        )
    )
    await session.commit()
    result = await list_run_stages(task_id, run_id, session)
    draft = result["data"][0]
    assert draft["prompt_tokens"] == 1234
    assert draft["completion_tokens"] == 821
    assert draft["total_tokens"] == 2055
    assert draft["cached_tokens"] == 617
