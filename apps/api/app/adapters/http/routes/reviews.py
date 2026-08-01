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
from app.adapters.persistence.style_repository import StyleRepositoryImpl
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
    # 可选: 勾选「诊断并进化写作风格」触发异步风格诊断 (self-evolving style)。
    # 诊断不阻塞返工 run; 完成后在风格下生成一条 PENDING 进化提案待人工裁决。
    diagnose_style: bool = False
    # diagnose_style=True 时, 人工选中的有问题段落锚点 (paragraph_id); None 或
    # 空列表 = 传全文。仅本次返工证据 + 进化履历喂给诊断 LLM。
    diagnose_paragraph_ids: Optional[list[str]] = None
    # US5 self-evolving — diagnose-style per-call LLM provider override.
    # None → fan-out uses task's pinned provider (today's behaviour);
    # explicit uuid → validates against ``llm_provider_config`` table
    # (404 on miss, 422 on inactive) and forwards to the worker.
    diagnose_provider_id: Optional[uuid.UUID] = None
    # US5 self-evolving — diagnose-style per-call thinking-mode override.
    # Tri-state: None → keep construction-time default; True/False →
    # bind(extra_body={"thinking": thinking_override_payload(...)}).
    diagnose_enable_thinking: Optional[bool] = None
    # AC-14 — the WritingStyleVersion whose description is the diagnosis
    # BASELINE. None → worker uses ``task.style_version_id`` (today's
    # behaviour). Explicit uuid → validated 404/422 same-style in
    # RequestReworkHandler before the rework commits.
    diagnose_style_version_id: Optional[uuid.UUID] = None


class DiagnoseStyleBody(BaseModel):
    """POST /article-versions/{id}/diagnose-style — manually trigger a style
    diagnosis on this version (independent of rework). Fan out
    ``diagnose_style_run``; does NOT rework / create a run / touch task status."""
    paragraph_ids: Optional[list[str]] = None  # None/empty = full text
    # US5 self-evolving — per-call LLM provider override (matches the
    # ``extract_style`` / ``optimize_style`` per-call override pattern).
    # None → fan-out uses task's pinned provider; explicit uuid →
    # validates 404/422 here before fan-out.
    provider_id: Optional[uuid.UUID] = None
    # US5 self-evolving — per-call thinking-mode override (tri-state,
    # see ``RequestReworkCommand.diagnose_enable_thinking``).
    enable_thinking: Optional[bool] = None
    # AC-14 — the WritingStyleVersion whose description is the diagnosis
    # BASELINE. None → worker uses ``task.style_version_id`` (today's
    # behaviour). Explicit uuid → validated 404/422 same-style here before
    # fan-out (mirrors ``SubmitReworkBody.diagnose_style_version_id``).
    # Field name drops the ``diagnose_`` prefix to stay consistent with the
    # sibling ``provider_id`` / ``enable_thinking`` on THIS body (no rework
    # fields to disambiguate from).
    style_version_id: Optional[uuid.UUID] = None


def _container(session: AsyncSession):
    task_repo = ArticleTaskRepositoryImpl(session)
    run_repo = TaskRunRepositoryImpl(session)
    version_repo = ArticleVersionRepositoryImpl(session)
    review_repo = ReviewRepositoryImpl(session)
    llm_repo = LlmProviderRepositoryImpl(session)
    style_repo = StyleRepositoryImpl(session)
    event_store = SQLEventStore(session)
    return {
        "task_repo": task_repo,
        "run_repo": run_repo,
        "version_repo": version_repo,
        "review_repo": review_repo,
        # Exposed for ``diagnose-style`` route's per-call provider +
        # baseline-version validation (US5 self-evolving / AC-14); also
        # consumed by the ``request_rework`` handler via constructor
        # injection below.
        "llm_repo": llm_repo,
        "style_repo": style_repo,
        "submit_review": SubmitReviewHandler(task_repo, run_repo, version_repo, review_repo, event_store),
        "request_rework": RequestReworkHandler(
            task_repo,
            run_repo,
            version_repo,
            event_store,
            llm_repo=llm_repo,
            style_repo=style_repo,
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
        diagnose_style=body.diagnose_style,
        diagnose_paragraph_ids=body.diagnose_paragraph_ids,
        diagnose_provider_id=body.diagnose_provider_id,
        diagnose_enable_thinking=body.diagnose_enable_thinking,
        diagnose_style_version_id=body.diagnose_style_version_id,
    )
    new_run = await deps["request_rework"].handle(cmd)
    return {"data": {"new_run_id": str(new_run.id)}}


@router.post("/{version_id}/diagnose-style", status_code=status.HTTP_202_ACCEPTED)
async def diagnose_style(
    version_id: uuid.UUID,
    body: DiagnoseStyleBody,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Self-evolving style — manually trigger a diagnosis on this version
    (independent of rework). Fan out ``diagnose_style_run``; does NOT rework,
    create a run, or touch task status. The result lands as a PENDING proposal
    in the style's「进化建议」区. Independent of the /rework diagnose flag so
    the human can diagnose even after deciding (e.g. from the stage timeline).

    US5 self-evolving — supports per-call provider + thinking-mode overrides
    (``provider_id`` + ``enable_thinking``); validated BEFORE fan-out so a
    bogus or inactive provider fails cleanly with 404 / 422 instead of
    burning a worker slot. Validation mirrors the /rework ``llm_repo``
    pattern in :class:`SubmitReworkBody` so behaviour stays consistent.
    """
    import json

    from loguru import logger

    from app.domain.shared.errors import NotFoundError, ValidationError
    from app.infrastructure.celery.app import celery_app

    deps = _container(session)
    version = await deps["version_repo"].get(version_id)
    if version is None:
        raise NotFoundError(f"article version {version_id} not found")

    # US5 self-evolving — validate provider override up-front.
    if body.provider_id is not None:
        provider = await deps["llm_repo"].get(body.provider_id)
        if provider is None:
            raise NotFoundError(
                f"llm_provider_config {body.provider_id} not found",
                details={"provider_id": str(body.provider_id)},
            )
        if not provider.is_active:
            raise ValidationError(
                f"llm_provider_config {body.provider_id} is inactive",
                details={"provider_id": str(body.provider_id)},
            )

    # AC-14 — validate the diagnosis BASELINE version (same-style) before
    # fan-out, mirroring the /rework path (``RequestReworkHandler``). None
    # → worker falls back to ``task.style_version_id``; explicit uuid →
    # resolve against the task's pinned style. Done here (not in the
    # worker) so a broken baseline fails fast with a clear 404/422 instead
    # of degrading to a silent PARSE_FAILED proposal.
    if body.style_version_id is not None:
        task = await deps["task_repo"].get(version.task_id)
        if task is None:
            raise NotFoundError(
                f"task {version.task_id} not found",
                details={"task_id": str(version.task_id)},
            )
        from app.application.style_version_validation import (
            resolve_diagnose_base_style_version,
        )

        _base, reason = await resolve_diagnose_base_style_version(
            deps["style_repo"],
            pinned_version_id=task.style_version_id,
            requested_version_id=body.style_version_id,
        )
        if reason in {"pin_not_found", "not_found"}:
            raise NotFoundError(
                "diagnose baseline writing style version not found",
                details={"style_version_id": str(body.style_version_id)},
            )
        if reason == "cross_style":
            raise ValidationError(
                "style_version_id must belong to the task's writing style",
                details={"style_version_id": str(body.style_version_id)},
            )

    try:
        celery_app.send_task(
            "app.worker.tasks.diagnose_style.diagnose_style_run",
            args=[
                str(version.task_id),
                str(version_id),
                json.dumps(body.paragraph_ids),
                # json.dumps(None) → "null"; the worker treats empty/"null"
                # as "no override", preserving today's path.
                json.dumps(str(body.provider_id) if body.provider_id is not None else None),
                json.dumps(body.enable_thinking),
                # AC-14 — baseline WritingStyleVersion override (validated
                # same-style above); "null" → worker falls back to task pin.
                json.dumps(
                    str(body.style_version_id)
                    if body.style_version_id is not None
                    else None
                ),
            ],
        )
    except Exception as exc:  # noqa: BLE001 — broker outage
        logger.warning("diagnose-style fan-out failed version={}: {}", version_id, exc)
        raise ValidationError("触发诊断失败，请稍后重试")
    return {"data": {"status": "diagnosing", "version_id": str(version_id)}}
