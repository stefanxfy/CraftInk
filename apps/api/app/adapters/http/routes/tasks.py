"""Tasks HTTP routes (US1 + US4 + US7).

Endpoints:
    GET    /v1/tasks                       List + filter + sort + paginate.
    POST   /v1/tasks                       Create.
    GET    /v1/tasks/{task_id}             Detail with latest run.
    POST   /v1/tasks/{task_id}/cancel      Cancel task (Idempotency-Key friendly).
    POST   /v1/tasks/{task_id}/retry       Re-queue a FAILED/CANCELLED task with a new run.
    DELETE /v1/tasks/{task_id}             Hard delete + cascade (FAILED / CANCELLED only).
    GET    /v1/tasks/{task_id}/runs        Run history (oldest first).
    GET    /v1/tasks/{task_id}/runs/{run_id}
    GET    /v1/tasks/{task_id}/observability  US7/T146 snapshot for review-prep page.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from threading import Lock
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.celery.app import celery_app
from app.infrastructure.db.models import ReviewORM
from app.infrastructure.db.session import get_session

from app.application.commands.create_task import CreateTaskCommand, CreateTaskHandler
from app.application.commands.cancel_task import CancelTaskCommand, CancelTaskHandler
from app.application.commands.delete_task import DeleteTaskCommand, DeleteTaskHandler
from app.application.commands.retry_task import RetryTaskCommand, RetryTaskHandler
from app.application.queries.list_tasks import ListTasksQuery, ListTasksHandler
from app.application.queries.task_queries import (
    GetTaskDetailQuery,
    GetTaskDetailHandler,
)
from app.application.services.usage_aggregation import UsageAggregationService
from app.application.services.observability import ObservabilityService
from app.application.queries.observability import (
    GetObservabilityHandler,
    GetObservabilityQuery,
)

from app.adapters.events.event_store import SQLEventStore
from app.adapters.persistence.task_repository import (
    ArticleTaskRepositoryImpl,
    ArticleVersionRepositoryImpl,
    ReviewRepositoryImpl,
    TaskRunRepositoryImpl,
    TaskRunStageRepositoryImpl,
)
from app.adapters.persistence.style_repository import StyleRepositoryImpl
from app.adapters.persistence.llm_repository import LlmProviderRepositoryImpl


router = APIRouter()

# ----------------------------------------------------------------------------
# Idempotency-Key cache (contracts/README §4)
#
# Single-process MVP. Replace with Redis (Keyspace.WS_RATE_LIMIT neighbour)
# once we scale past one worker. Cap ~10k entries to bound memory.
# ----------------------------------------------------------------------------
_IDEMPOTENCY_TTL_SECONDS = 600  # 10 minutes
_IDEMPOTENCY_MAX_ENTRIES = 10_240


class _IdempotencyCache:
    def __init__(self) -> None:
        self._store: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = Lock()

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, payload = entry
            if expires_at <= time.time():
                self._store.pop(key, None)
                return None
            return payload

    def put(self, key: str, payload: dict[str, Any]) -> None:
        with self._lock:
            if len(self._store) >= _IDEMPOTENCY_MAX_ENTRIES:
                # Crude eviction: drop the oldest by expires_at. Sufficient
                # for MVP; does not preserve strict LRU ordering.
                oldest = min(self._store.items(), key=lambda kv: kv[1][0])[0]
                self._store.pop(oldest, None)
            self._store[key] = (time.time() + _IDEMPOTENCY_TTL_SECONDS, payload)


_idempotency_cache = _IdempotencyCache()


class CreateTaskBody(BaseModel):
    topic: str = Field(min_length=1, max_length=200)
    max_reflection_rounds: int = Field(default=2, ge=1, le=5)
    web_search_enabled: bool = False
    use_knowledge_base: bool = True
    selected_material_ids: list[uuid.UUID] = Field(default_factory=list)
    style_id: uuid.UUID
    llm_provider_config_id: uuid.UUID
    # True = 分段生成(逐段流式推送);False = 一次性整篇(默认)。存 task 字段。
    paragraph_mode: bool = False
    # 创作指引(可选, <=200 字)。填了则在每个生成环节(草稿/反思/重写)的
    # system prompt 拼接, 平行于 writing_style。空 = 无额外指引。
    writing_guidance: str | None = Field(default=None, max_length=200)


class CancelTaskBody(BaseModel):
    reason: str | None = None


def _container(session: AsyncSession):
    """Compose repositories + handlers per-request."""
    task_repo = ArticleTaskRepositoryImpl(session)
    run_repo = TaskRunRepositoryImpl(session)
    stage_repo = TaskRunStageRepositoryImpl(session)
    version_repo = ArticleVersionRepositoryImpl(session)
    review_repo = ReviewRepositoryImpl(session)
    style_repo = StyleRepositoryImpl(session)
    llm_repo = LlmProviderRepositoryImpl(session)
    event_store = SQLEventStore(session)
    return {
        "task_repo": task_repo,
        "run_repo": run_repo,
        "stage_repo": stage_repo,
        "version_repo": version_repo,
        "review_repo": review_repo,
        "style_repo": style_repo,
        "llm_repo": llm_repo,
        "event_store": event_store,
        "usage_service": UsageAggregationService(session),
        "observability_service": ObservabilityService(session),
        "create_task": CreateTaskHandler(task_repo, run_repo, style_repo, llm_repo),
        "cancel_task": CancelTaskHandler(task_repo, run_repo, event_store),
        "retry_task": RetryTaskHandler(task_repo, run_repo, event_store),
        "delete_task": DeleteTaskHandler(task_repo),
        "list_tasks": ListTasksHandler(task_repo),
        "task_detail": GetTaskDetailHandler(task_repo, run_repo, version_repo),
        "get_observability": GetObservabilityHandler(ObservabilityService(session)),
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_task(body: CreateTaskBody, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    deps = _container(session)
    cmd = CreateTaskCommand(
        topic=body.topic,
        max_reflection_rounds=body.max_reflection_rounds,
        web_search_enabled=body.web_search_enabled,
        use_knowledge_base=body.use_knowledge_base,
        selected_material_ids=body.selected_material_ids,
        style_id=body.style_id,
        llm_provider_config_id=body.llm_provider_config_id,
        paragraph_mode=body.paragraph_mode,
        writing_guidance=body.writing_guidance,
        created_by=uuid.uuid4(),  # single-user MVP: replace with auth id once auth lands
    )
    task, run = await deps["create_task"].handle(cmd)
    # Enqueue the worker. The AsyncResult.id is the Celery task id we need
    # to revoke on cancellation (T094 / FR-021). Persist it on the run so
    # CancelTaskHandler can find it without going through the broker.
    result = celery_app.send_task(
        "app.worker.tasks.run_task.run_task_run",
        args=[str(task.id), str(run.id)],
    )
    if result and result.id:
        run.celery_task_id = result.id
        await deps["run_repo"].update(run)
    return {
        "data": {
            "id": str(task.id),
            "topic": task.topic,
            "status": task.status,
            "created_at": task.created_at.isoformat(),
        }
    }


@router.get("")
async def list_tasks(
    status_filter: str | None = Query(
        default=None,
        alias="status",
        description="Single status filter (legacy); prefer ?statuses=RUNNING&statuses=FAILED",
    ),
    statuses: list[str] | None = Query(default=None, description="Multi-status filter chips"),
    keyword: str | None = None,
    sort: str = "updated_at",
    order: str = "desc",
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """List article tasks.

    Accepts either ``?status=RUNNING`` (legacy single-value) or
    ``?statuses=RUNNING&statuses=FAILED`` (modern chips). When both are
    passed the union is used; the test suite asserts the union semantics
    so callers can mix without surprise.
    """
    deps = _container(session)

    # Union: UI may send both for forward/backward compat.
    merged: list[str] = []
    for s in (statuses or []):
        if s and s not in merged:
            merged.append(s)
    if status_filter and status_filter not in merged:
        merged.append(status_filter)

    query = ListTasksQuery(
        statuses=merged or None,
        keyword=keyword,
        sort=sort,
        order=order,
        page=page,
        page_size=page_size,
    )
    rows, total = await deps["list_tasks"].handle(query)
    return {
        "data": [
            {
                "id": str(t.id),
                "topic": t.topic,
                "status": t.status,
                "updated_at": t.updated_at.isoformat(),
            }
            for t in rows
        ],
        "meta": {"total": total, "page": page, "page_size": page_size},
    }


@router.get("/{task_id}")
async def get_task(task_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    deps = _container(session)
    detail = await deps["task_detail"].handle(GetTaskDetailQuery(task_id=task_id))
    if detail is None:
        return {"data": None}
    task, run, version = detail
    # FR-020 / SC-009 — usage rollup + per-run breakdown. Two SELECTs
    # against the same indexes; cheap enough to do synchronously with
    # the detail call. If profiling later shows a hotspot, fold the
    # SQL into a single CTE without changing the route contract.
    usage_agg = await deps["usage_service"].aggregate(task.id)
    usage_breakdown = await deps["usage_service"].breakdown(task.id)

    # 2026-07-29 reversal: rich style snapshot. The task pins a
    # SPECIFIC style version (``style_version_id``), not a style group.
    # The frontend needs the parent style GROUP id (for matching against
    # ``styles.data`` on the list page) PLUS the pinned version (for
    # badges / "this is the version that was in effect when the task ran")
    # PLUS the version's full record (description, source, label) so a
    # user reading the task detail can see EXACTLY what style the drafter
    # was using. Two SELECTs (version + parent style group); only fired
    # if the task has a style_version_id (legacy edge case where some
    # path omitted it — should not happen post-0014 backfill).
    style_snapshot: dict[str, Any] | None = None
    if task.style_version_id is not None:
        # Rename to `style_version` / `writing_style` — the outer `version`
        # local at the top of this function is the ARTICLE version
        # (``detail[2]``). Shadowing it with a StyleVersion here would make
        # ``version.version_index`` at the ``latest_version`` block below
        # resolve against the wrong object (StyleVersion lacks
        # ``version_index``) → 500 AttributeError on every GET /tasks/{id}
        # with a style bound. 2026-07-29 BUG introduced and self-caught.
        style_version = await deps["style_repo"].get_version(task.style_version_id)
        if style_version is not None:
            writing_style = await deps["style_repo"].get_style(style_version.writing_style_id)
            if writing_style is not None:
                style_snapshot = {
                    "style_id": str(writing_style.id),
                    "style_name": writing_style.name,
                    "style_version_id": str(style_version.id),
                    "style_version": {
                        "id": str(style_version.id),
                        "description": style_version.description,
                        "source": style_version.source,
                        "version_label": style_version.version_label,
                        "created_at": style_version.created_at.isoformat(),
                    },
                }

    return {
        "data": {
            "id": str(task.id),
            "topic": task.topic,
            "status": task.status,
            "max_reflection_rounds": task.max_reflection_rounds,
            # Legacy single field. Kept for backward compat with the
            # frontend's existing matchers; equals the GROUP id so
            # ``styles.data.find(s => s.id === task.style_id)`` still
            # works. Use ``style.style_id`` below for the new contract.
            "style_id": (
                style_snapshot["style_id"] if style_snapshot else None
            ),
            "style": style_snapshot,
            "style_version_id": (
                style_snapshot["style_version_id"] if style_snapshot else None
            ),
            "llm_provider_config_id": str(task.llm_provider_config_id)
            if task.llm_provider_config_id
            else None,
            "web_search_enabled": task.web_search_enabled,
            "paragraph_mode": task.paragraph_mode,
            "writing_guidance": task.writing_guidance or None,
            "selected_material_ids": [str(m) for m in task.selected_material_ids],
            "latest_run": {
                "id": str(run.id),
                "status": run.status,
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            }
            if run
            else None,
            "latest_version": {
                "id": str(version.id),
                "version_index": version.version_index,
                "status": version.status,
            }
            if version
            else None,
            "usage": {
                **usage_agg.as_dict(),
                "breakdown": [r.as_dict() for r in usage_breakdown],
            },
        }
    }


@router.get("/{task_id}/versions")
async def list_task_versions(
    task_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """List all article versions for a task, ordered by ``version_index`` ASC.

    US5 / T126 — feeds the frontend ``ArticleDiffView`` (which picks two
    versions to compare side-by-side). Returns ``{data: []}`` when the
    task has no versions yet (no diff possible).
    """
    version_repo = ArticleVersionRepositoryImpl(session)
    versions = await version_repo.list_for_task(task_id)
    return {
        "data": [
            {
                "id": str(v.id),
                "version_index": v.version_index,
                "status": v.status,
            }
            for v in sorted(versions, key=lambda x: x.version_index)
        ]
    }


@router.post("/{task_id}/cancel")
async def cancel_task(
    task_id: uuid.UUID,
    body: CancelTaskBody | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    deps = _container(session)

    # contracts/README §4 Idempotency-Key: a second request carrying the
    # same key within the TTL returns the original response instead of
    # raising ALREADY_TERMINAL on a duplicate retry.
    if idempotency_key:
        cached = _idempotency_cache.get(idempotency_key)
        if cached is not None:
            return cached

    cmd = CancelTaskCommand(task_id=task_id, reason=(body.reason if body else None))
    task = await deps["cancel_task"].handle(cmd)
    response = {"data": {"id": str(task.id), "status": task.status}}

    if idempotency_key:
        _idempotency_cache.put(idempotency_key, response)

    return response


@router.post("/{task_id}/retry")
async def retry_task(
    task_id: uuid.UUID,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Re-queue a FAILED/CANCELLED task with a brand-new TaskRun.

    Mirrors the cancel endpoint's Idempotency-Key pattern: a retry of the
    same key within the TTL returns the cached response instead of
    spawning a second run. Without a key, the handler is free to be
    called twice — but the state machine + the ``retryable`` set guard
    against the worst race (a second call sees the task already QUEUED
    and raises 409 NOT_RETRYABLE).

    Returns 200 with ``{data: {id, run_id, run_index, status}}``. Status
    is always ``QUEUED`` on success — the worker will flip it to
    ``RUNNING`` on the next checkpoint.
    """
    deps = _container(session)

    if idempotency_key:
        cached = _idempotency_cache.get(idempotency_key)
        if cached is not None:
            return cached

    cmd = RetryTaskCommand(task_id=task_id)
    new_run, _ = await deps["retry_task"].handle(cmd)
    response = {
        "data": {
            "id": str(task_id),
            "run_id": str(new_run.id),
            "run_index": new_run.run_index,
            "status": "QUEUED",
        }
    }

    if idempotency_key:
        _idempotency_cache.put(idempotency_key, response)

    return response


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_task(
    task_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> None:
    """Hard-delete a task and every dependent row.

    Allowed only for tasks in a ``DELETABLE`` status (``FAILED`` /
    ``CANCELLED``). Anything else raises ``IllegalStateTransition`` →
    409, so the UI must hide the button for non-deletable rows (it
    does). Returns 204 No Content on success; 404 if the task does
    not exist. The session is committed implicitly by FastAPI when the
    handler returns without raising.
    """
    deps = _container(session)
    cmd = DeleteTaskCommand(task_id=task_id)
    await deps["delete_task"].handle(cmd)
    # 204 — no body. FastAPI converts the None return to empty bytes
    # with the declared 204 status.
    return None


@router.get("/{task_id}/runs")
async def list_runs(task_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    deps = _container(session)
    runs = await deps["run_repo"].list_for_task(task_id)
    return {
        "data": [
            {
                "id": str(r.id),
                "run_index": r.run_index,
                "status": r.status,
                "started_at": r.started_at.isoformat() if r.started_at else None,
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            }
            for r in runs
        ]
    }


@router.get("/{task_id}/runs/{run_id}")
async def get_run(task_id: uuid.UUID, run_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    deps = _container(session)
    run = await deps["run_repo"].get(run_id)
    if run is None:
        return {"data": None}
    return {"data": {"id": str(run.id), "task_id": str(run.task_id), "status": run.status, "run_index": run.run_index}}


@router.get("/{task_id}/runs/{run_id}/stages")
async def list_run_stages(
    task_id: uuid.UUID, run_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """Per-actor stage timeline for a run (refresh-resilient).

    Returns every DRAFT / REFLECT_n / REWRITE_n / REVIEW row in execution
    order, each carrying the model's ``reasoning_content`` (CoT, verbatim —
    single-user project, user decision 2026-07) + a ``result_summary``. The
    frontend rebuilds the stage timeline from this after a page refresh.

    When the run's terminal REVIEW stage has a version that already received
    a human review, a synthetic ``stage_type=REVIEWED`` row is appended so
    the timeline shows an 「已审核」 node carrying the review outcome
    (decision / score / rating_detail / rework_suggestion / comment) — this
    is a pure DTO, never persisted (the human review is run-external, so it
    does not belong in ``task_run_stages``).
    """
    deps = _container(session)
    stages = await deps["stage_repo"].list_for_run(run_id)
    data: list[dict[str, Any]] = [
        {
            "id": str(s.id),
            "run_id": str(s.run_id),
            "task_id": str(s.task_id),
            "stage_key": s.stage_key,
            "stage_type": s.stage_type,
            "status": s.status,
            "round_index": s.round_index,
            "reasoning_content": s.reasoning_content,
            "result_summary": s.result_summary or {},
            "article_version_id": str(s.article_version_id) if s.article_version_id else None,
            "reflection_round_id": str(s.reflection_round_id) if s.reflection_round_id else None,
            "started_at": s.started_at.isoformat() if s.started_at else None,
            "finished_at": s.finished_at.isoformat() if s.finished_at else None,
            "elapsed_ms": s.elapsed_ms,
            "prompt_tokens": s.prompt_tokens,
            "completion_tokens": s.completion_tokens,
            "total_tokens": s.total_tokens,
            "cached_tokens": s.cached_tokens,
            "created_at": s.created_at.isoformat() if s.created_at else None,
        }
        for s in stages
    ]

    # Synthetic 「已审核」 node — see docstring. Resolves the run's terminal
    # REVIEW stage → its article_version_id → the latest ReviewORM on that
    # version (created_at desc). Scoped per-run so a rework's review never
    # leaks onto the wrong run.
    review_stage = next(
        (s for s in stages if s.stage_type == "REVIEW" and s.article_version_id),
        None,
    )
    if review_stage is not None and review_stage.article_version_id is not None:
        review_orm = (
            await session.execute(
                select(ReviewORM)
                .where(ReviewORM.article_version_id == review_stage.article_version_id)
                .order_by(ReviewORM.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if review_orm is not None:
            reviewed_at = (
                review_orm.created_at.isoformat() if review_orm.created_at else None
            )
            data.append(
                {
                    "id": f"reviewed-{review_orm.id}",
                    "run_id": str(run_id),
                    "task_id": str(task_id),
                    "stage_key": "REVIEWED",
                    "stage_type": "REVIEWED",
                    "status": "COMPLETED",
                    "round_index": None,
                    "reasoning_content": None,
                    "result_summary": {
                        "decision": review_orm.decision,
                        "score": review_orm.score,
                        "rating_detail": review_orm.rating_detail or {},
                        "rework_suggestion": review_orm.rework_suggestion,
                        "comment": review_orm.comment,
                        "reviewed_at": reviewed_at,
                    },
                    "article_version_id": str(review_stage.article_version_id),
                    "reflection_round_id": None,
                    "started_at": None,
                    "finished_at": reviewed_at,
                    "elapsed_ms": None,
                    "prompt_tokens": None,
                    "completion_tokens": None,
                    "total_tokens": None,
                    "cached_tokens": None,
                    "created_at": reviewed_at,
                }
            )

    return {"data": data}


# ----------------------------------------------------------------------------
# US7 / T146 — Observability snapshot for the review-prep page.
# ----------------------------------------------------------------------------


@router.get("/{task_id}/observability")
async def get_observability(
    task_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    deps = _container(session)
    snapshot = await deps["get_observability"].handle(GetObservabilityQuery(task_id=task_id))
    if snapshot is None:
        return {"data": None}
    return {"data": snapshot.as_dict()}
