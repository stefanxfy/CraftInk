"""Review HTTP routes — submit review (US1 / FR-016 / FR-017 / FR-018)."""
from __future__ import annotations

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.commands.submit_review import SubmitReviewCommand, SubmitReviewHandler
from app.application.commands.request_rework import RequestReworkCommand, RequestReworkHandler
from app.adapters.events.event_store import SQLEventStore
from app.infrastructure.db.session import get_session

from app.adapters.persistence.llm_repository import LlmProviderRepositoryImpl
from app.adapters.persistence.task_repository import (
    ArticleTaskRepositoryImpl,
    ArticleVersionRepositoryImpl,
    ReviewRepositoryImpl,
    TaskRunRepositoryImpl,
)


router = APIRouter()


class RatingDetailBody(BaseModel):
    factuality: int = Field(ge=0, le=100)
    style_match: int = Field(ge=0, le=100)
    readability: int = Field(ge=0, le=100)


class SubmitReviewBody(BaseModel):
    score: int = Field(ge=0, le=100)
    comment: str = ""
    rating_detail: RatingDetailBody | None = None
    decision: str = "APPROVE"
    rework_suggestion: Optional[str] = None
    requested_reflection_rounds: Optional[int] = Field(default=None, ge=1, le=5)

    @field_validator("decision")
    @classmethod
    def _decision_ok(cls, v: str) -> str:
        if v not in {"APPROVE", "REQUEST_REWORK"}:
            raise ValueError("decision must be APPROVE or REQUEST_REWORK")
        return v


class SubmitReworkBody(BaseModel):
    requested_reflection_rounds: int = Field(ge=1, le=5)
    rework_suggestion: str = ""
    llm_provider_config_id: Optional[uuid.UUID] = None
    # 可选: 返工时切换分段生成模式 (None=沿用 task 当前值)。
    paragraph_mode: Optional[bool] = None


def _container(session: AsyncSession):
    task_repo = ArticleTaskRepositoryImpl(session)
    run_repo = TaskRunRepositoryImpl(session)
    version_repo = ArticleVersionRepositoryImpl(session)
    review_repo = ReviewRepositoryImpl(session)
    llm_repo = LlmProviderRepositoryImpl(session)
    event_store = SQLEventStore(session)
    return {
        "task_repo": task_repo,
        "run_repo": run_repo,
        "version_repo": version_repo,
        "review_repo": review_repo,
        "submit_review": SubmitReviewHandler(task_repo, run_repo, version_repo, review_repo, event_store),
        "request_rework": RequestReworkHandler(
            task_repo, run_repo, version_repo, event_store, llm_repo=llm_repo
        ),
    }


@router.get("/{version_id}/reviews")
async def list_version_reviews(
    version_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """List human reviews attached to ONE article version, newest first.

    ``ReviewRepositoryImpl.list_for_version`` orders by ``created_at desc``,
    so ``data[0]`` is the most recent review of THIS version. The review-prep
    panel reads only this — NOT the task-level observability ``latest_*``
    (which spans every version) — so that after a rework the new version's
    「人工评价」 card correctly hides (empty array) instead of showing the
    previous version's stale review. A version has 0..1 reviews in practice
    (rework always mints a fresh version), but the list shape stays general.
    """
    repo = ReviewRepositoryImpl(session)
    reviews = await repo.list_for_version(version_id)
    return {
        "data": [
            {
                "id": str(r.id),
                "score": r.score,
                "decision": r.decision,
                "comment": r.comment,
                "rework_suggestion": r.rework_suggestion,
            }
            for r in reviews
        ]
    }


@router.post("/{version_id}/reviews", status_code=status.HTTP_201_CREATED)
async def submit_review(
    version_id: uuid.UUID,
    body: SubmitReviewBody,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    deps = _container(session)
    handler = deps["submit_review"]
    cmd = SubmitReviewCommand(
        article_version_id=version_id,
        reviewer_id=uuid.uuid4(),  # single-user MVP
        score=body.score,
        comment=body.comment,
        rating_detail=body.rating_detail.model_dump() if body.rating_detail else {},
        decision=body.decision,
        rework_suggestion=body.rework_suggestion,
        requested_reflection_rounds=body.requested_reflection_rounds,
    )
    review, task_status = await handler.handle(cmd)

    return {
        "data": {
            "id": str(review.id),
            "score": review.score,
            "decision": review.decision,
            "task_status": task_status,
        }
    }


@router.post("/{version_id}/rework", status_code=status.HTTP_202_ACCEPTED)
async def request_rework(
    version_id: uuid.UUID,
    body: SubmitReworkBody,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    deps = _container(session)
    cmd = RequestReworkCommand(
        article_version_id=version_id,
        requested_reflection_rounds=body.requested_reflection_rounds,
        rework_suggestion=body.rework_suggestion,
        llm_provider_config_id=body.llm_provider_config_id,
        paragraph_mode=body.paragraph_mode,
    )
    new_run = await deps["request_rework"].handle(cmd)
    return {"data": {"new_run_id": str(new_run.id)}}
