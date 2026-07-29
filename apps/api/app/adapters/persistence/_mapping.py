"""Domain ↔ ORM mapping helpers shared by repositories.

We deliberately keep these small and pure so each repository stays readable.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from app.domain.style.style import StyleVersion
from app.domain.task.article_task import ArticleTask
from app.domain.task.reflection import ReflectionRound
from app.domain.task.stage import TaskRunStage
from app.domain.task.task_run import ArticleVersion, TaskRun
from app.domain.task.review import Review


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None:
        return None
    return uuid.UUID(str(value))


def task_from_orm(row) -> ArticleTask:
    return ArticleTask(
        id=row.id,
        created_at=row.created_at,
        updated_at=row.updated_at,
        topic=row.topic,
        status=row.status,
        max_reflection_rounds=row.max_reflection_rounds,
        web_search_enabled=row.web_search_enabled,
        use_knowledge_base=row.use_knowledge_base,
        selected_material_ids=[uuid.UUID(str(x)) for x in (row.selected_material_ids or [])],
        # 2026-07-29 reversal: tasks pin a SPECIFIC version, not a style.
        # ``row.style_id`` no longer exists on ``ArticleTaskORM`` — was
        # renamed to ``style_version_id`` by migration 0014. Reading the
        # wrong column here would silently slip past type-checkers and
        # produce an ArticleTask with a None style_version_id at runtime.
        style_version_id=row.style_version_id,
        llm_provider_config_id=row.llm_provider_config_id,
        score_threshold_pass=row.score_threshold_pass,
        paragraph_mode=row.paragraph_mode,
        writing_guidance=row.writing_guidance or "",
        created_by=row.created_by,
    )


def style_version_from_orm(row) -> StyleVersion:
    """Map a ``WritingStyleVersionORM`` row to the domain entity.

    Mirrors the inverse of ``StyleRepositoryImpl._hydrate_version``; kept
    here so callers that materialise the entity outside the repository
    (route handlers building response DTOs, tests, conftest seeds) stay
    consistent with the canonical hydration path.
    """
    return StyleVersion(
        id=row.id,
        writing_style_id=row.writing_style_id,
        description=row.description or "",
        source=row.source,
        version_label=row.version_label,
        created_at=row.created_at,
        created_by=row.created_by,
    )


def run_from_orm(row) -> TaskRun:
    return TaskRun(
        id=row.id,
        created_at=row.created_at,
        updated_at=_now(),
        task_id=row.task_id,
        run_index=row.run_index,
        status=row.status,
        started_at=row.started_at,
        finished_at=row.finished_at,
        error_code=row.error_code,
        error_message=row.error_message,
        celery_task_id=getattr(row, "celery_task_id", None),
    )


def version_from_orm(row) -> ArticleVersion:
    return ArticleVersion(
        id=row.id,
        created_at=row.created_at,
        updated_at=_now(),
        run_id=row.run_id,
        task_id=row.task_id,
        version_index=row.version_index,
        title=row.title or "",
        status=row.status,
        snapshot_diff_summary=row.snapshot_diff_summary or {},
    )


def review_from_orm(row) -> Review:
    return Review(
        id=row.id,
        created_at=row.created_at,
        updated_at=_now(),
        article_version_id=row.article_version_id,
        reviewer_id=row.reviewer_id,
        score=row.score,
        comment=row.comment or "",
        rating_detail=row.rating_detail or {},
        decision=row.decision,
        rework_suggestion=row.rework_suggestion,
        requested_reflection_rounds=row.requested_reflection_rounds,
    )


def reflection_from_orm(row) -> ReflectionRound:
    """Map a ``ReflectionRoundORM`` row to the domain entity.

    The ORM stores ``rewrite_summary`` as nullable for forward-compatibility;
    the domain contract treats it as a (possibly empty) string. We coerce
    ``None`` → ``""`` here so the graph + UI never see ``None`` mid-rewrite.
    """
    return ReflectionRound(
        id=row.id,
        created_at=row.created_at,
        updated_at=_now(),
        run_id=row.run_id,
        round_index=row.round_index,
        article_version_id=_ensure_uuid(row.article_version_id),
        issues=list(row.issues or []),
        suggestions=list(row.suggestions or []),
        rewrite_summary=row.rewrite_summary or "",
        ai_score=row.ai_score,
        needs_optimization=row.needs_optimization,
        reflection_summary=row.reflection_summary or "",
    )


def stage_from_orm(row) -> TaskRunStage:
    """Map a ``TaskRunStageORM`` row to the domain entity.

    ``reasoning_content`` (model CoT) passes through verbatim — no redaction
    here (single-user project, user decision 2026-07). The redaction seam
    lives on a different entity (``ReflectionRound`` free-form fields) and
    never touches this path.
    """
    return TaskRunStage(
        id=row.id,
        created_at=row.created_at,
        updated_at=_now(),
        run_id=row.run_id,
        task_id=row.task_id,
        stage_key=row.stage_key,
        stage_type=row.stage_type,
        status=row.status,
        round_index=row.round_index,
        reasoning_content=row.reasoning_content,
        result_summary=dict(row.result_summary or {}),
        article_version_id=_ensure_uuid(row.article_version_id),
        reflection_round_id=_ensure_uuid(row.reflection_round_id),
        started_at=row.started_at,
        finished_at=row.finished_at,
        elapsed_ms=row.elapsed_ms,
    )
