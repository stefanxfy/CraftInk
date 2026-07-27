"""TaskRunStage entity — per-actor progress record for an article run.

Each LangGraph actor node (draft / reflect / rewrite) and the run terminal
(REVIEW) materialise one stage row so the UI can render a resumable,
per-stage timeline that survives a page refresh — and attach the model's
reasoning_content (CoT) so the user can inspect how each stage was produced.

User decision (2026-07): this project is single-user with no untrusted
audience, so the model's reasoning_content is persisted verbatim and
surfaced to the UI. The legacy redaction seam
(``redact_reflection_output`` in infrastructure/llm/redaction.py) is left
intact — it operates on a *different* data path (free-form reflection
fields on ``ReflectionRound``) and never touches this entity's
``reasoning_content`` (which arrives via
``AIMessage.additional_kwargs["reasoning_content"]`` after provider
normalization). The two layers coexist without coupling.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.domain.shared.aggregate import AggregateRoot


# Coarse-grained stage taxonomy (user decision: 草稿 / 第 N 轮反思 / 待审核).
# Each actor node writes its own row; the UI groups REFLECT+REWRITE of the
# same round_index together. REVIEW is the run-terminal stage.
STAGE_TYPES = frozenset({"DRAFT", "REFLECT", "REWRITE", "REVIEW"})

# A stage is RUNNING while the actor's invoke_structured is in flight, then
# transitions to COMPLETED (success) or FAILED (the actor raised). SKIPPED is
# reserved for future use (e.g. a no-op rewrite) — not written today but kept
# in the allowed set so the column type is forward-compatible.
STAGE_STATUSES = frozenset({"RUNNING", "COMPLETED", "FAILED", "SKIPPED"})


@dataclass
class TaskRunStage(AggregateRoot):
    """One actor invocation, persisted for refresh-resilient progress."""

    run_id: uuid.UUID
    task_id: uuid.UUID
    stage_key: str
    stage_type: str
    status: str = "RUNNING"
    round_index: int | None = None
    reasoning_content: str | None = None
    result_summary: dict[str, Any] = field(default_factory=dict)
    article_version_id: uuid.UUID | None = None
    reflection_round_id: uuid.UUID | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    elapsed_ms: int | None = None

    def __post_init__(self) -> None:
        if self.stage_type not in STAGE_TYPES:
            raise ValueError(
                f"stage_type must be one of {sorted(STAGE_TYPES)} (got {self.stage_type})"
            )
        if self.status not in STAGE_STATUSES:
            raise ValueError(
                f"status must be one of {sorted(STAGE_STATUSES)} (got {self.status})"
            )
        if not self.stage_key:
            raise ValueError("stage_key must be non-empty")

    def complete(
        self,
        *,
        reasoning_content: str | None = None,
        result_summary: dict[str, Any] | None = None,
        article_version_id: uuid.UUID | None = None,
        reflection_round_id: uuid.UUID | None = None,
        finished_at: datetime | None = None,
        elapsed_ms: int | None = None,
    ) -> None:
        """Transition RUNNING → COMPLETED and attach the actor's outputs.

        ``reasoning_content`` is the model's CoT, passed through verbatim
        (no redaction — single-user project, user decision 2026-07).
        """
        self.status = "COMPLETED"
        if reasoning_content is not None:
            self.reasoning_content = reasoning_content
        if result_summary is not None:
            self.result_summary = dict(result_summary)
        if article_version_id is not None:
            self.article_version_id = article_version_id
        if reflection_round_id is not None:
            self.reflection_round_id = reflection_round_id
        self.finished_at = finished_at
        self.elapsed_ms = elapsed_ms

    def fail(self, *, finished_at: datetime | None = None) -> None:
        """Mark the stage FAILED. Best-effort: the actor already raised, so
        persistence of this transition must not mask the original error."""
        self.status = "FAILED"
        self.finished_at = finished_at
