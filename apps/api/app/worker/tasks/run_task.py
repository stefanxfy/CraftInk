"""run_task_run — Celery task that drives a single TaskRun through LangGraph.

The interim placeholder (T045) is used during MVP bring-up; the full state graph
(T112) replaces it once Phase 7 finishes. Behaviour contract is identical.
"""
from __future__ import annotations

import uuid

from loguru import logger

from app.infrastructure.celery.app import celery_app
from app.infrastructure.langgraph.draft_only import run_draft_only


@celery_app.task(
    name="app.worker.tasks.run_task.run_task_run",
    bind=True,
    max_retries=0,  # per FR-012 contract (single retry at graph layer)
)
def run_task_run(self, task_id: str, run_id: str) -> dict[str, str]:
    """Execute a single task run end-to-end.

    Args:
        task_id: ArticleTask UUID string.
        run_id: TaskRun UUID string.

    Returns:
        Dict with terminal status; published via WS as the final event.
    """
    logger.info("run_task_run start task={} run={}", task_id, run_id)
    try:
        return run_draft_only(uuid.UUID(task_id), uuid.UUID(run_id))
    except Exception as exc:  # noqa: BLE001
        logger.exception("run_task_run failed: {}", exc)
        return {"task_id": task_id, "run_id": run_id, "status": "FAILED", "error": str(exc)}
