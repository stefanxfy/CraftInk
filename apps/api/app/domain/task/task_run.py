"""TaskRun + ArticleVersion entities (D-04 + FR-017).

Rework creates a *new* TaskRun, never overwrites. ArticleVersions belong to
exactly one Run, but they may share task_id so the UI can list history.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.domain.shared.aggregate import AggregateRoot
from app.domain.shared.errors import IllegalStateTransition, ValidationError
from app.domain.shared.aggregate import _now  # internal helper


RUN_TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})
RUN_TRANSITIONS: dict[str, frozenset[str]] = {
    "QUEUED": frozenset({"RUNNING", "CANCELLED"}),
    "RUNNING": frozenset({"COMPLETED", "FAILED", "CANCELLED"}),
    "COMPLETED": frozenset(),
    "FAILED": frozenset({"QUEUED"}),  # allow manual retry → new run by caller
    "CANCELLED": frozenset(),
}


@dataclass
class TaskRun(AggregateRoot):
    task_id: uuid.UUID = field(default_factory=uuid.uuid4)
    run_index: int = 1
    status: str = "QUEUED"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    # celery_task_id is the Celery-side identifier for the in-flight worker
    # task that drives this run. None when the run was never enqueued
    # (e.g. synchronous retry), or when the worker has finished. US4 T094
    # uses this to call `control.revoke` on cancellation.
    celery_task_id: str | None = None

    def __post_init__(self) -> None:
        if self.run_index < 1:
            raise ValidationError("run_index must be >= 1")

    def start(self) -> None:
        self._ensure_transition("RUNNING")
        self.status = "RUNNING"
        self.started_at = self.started_at or _now()

    def complete(self) -> None:
        self._ensure_transition("COMPLETED")
        self.status = "COMPLETED"
        self.finished_at = _now()

    def fail(self, code: str, message: str) -> None:
        self._ensure_transition("FAILED")
        self.status = "FAILED"
        self.error_code = code
        self.error_message = message
        self.finished_at = _now()

    def cancel(self) -> None:
        self._ensure_transition("CANCELLED")
        self.status = "CANCELLED"
        self.finished_at = _now()

    def _ensure_transition(self, target: str) -> None:
        allowed = RUN_TRANSITIONS.get(self.status, frozenset())
        if target not in allowed and self.status != target:
            raise IllegalStateTransition(
                f"task_run cannot transition from {self.status} to {target}",
                details={"from": self.status, "to": target, "allowed": sorted(allowed)},
            )


ARTICLE_VERSION_TERMINAL = frozenset({"COMPLETED", "DISCARDED"})
VERSION_TRANSITIONS = {
    "DRAFT": frozenset({"WAITING_REVIEW", "DISCARDED"}),
    "WAITING_REVIEW": frozenset({"COMPLETED", "DISCARDED", "DRAFT"}),
    "COMPLETED": frozenset(),
    "DISCARDED": frozenset(),
}


@dataclass
class ArticleVersion(AggregateRoot):
    run_id: uuid.UUID = field(default_factory=uuid.uuid4)
    task_id: uuid.UUID = field(default_factory=uuid.uuid4)
    version_index: int = 1
    title: str = ""
    status: str = "DRAFT"
    snapshot_diff_summary: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.version_index < 1:
            raise ValidationError("version_index must be >= 1")

    def request_review(self) -> None:
        self._ensure_transition("WAITING_REVIEW")
        self.status = "WAITING_REVIEW"

    def complete(self) -> None:
        self._ensure_transition("COMPLETED")
        self.status = "COMPLETED"

    def discard(self) -> None:
        self._ensure_transition("DISCARDED")
        self.status = "DISCARDED"

    def _ensure_transition(self, target: str) -> None:
        allowed = VERSION_TRANSITIONS.get(self.status, frozenset())
        if target not in allowed:
            raise IllegalStateTransition(
                f"version cannot transition from {self.status} to {target}",
                details={"from": self.status, "to": target, "allowed": sorted(allowed)},
            )
