"""ArticleTask aggregate root + strict state machine (D-08 / FR-012).

All transitions are checked against `TaskTransition`; illegal migrations raise
`IllegalStateTransition`. The state machine is intentionally narrow:

    DRAFT → QUEUED → RUNNING ⇄ REFLECTING → WAITING_REVIEW ⇄ REWORKING → COMPLETED
              ↑                                              ↓
              └────────────── QUEUED (rework creates new Run) ┘
                                       FAILED / CANCELLED  ──retry()──→  QUEUED (re-run)
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable

from app.domain.shared.errors import IllegalStateTransition, ValidationError
from app.domain.shared.aggregate import AggregateRoot


ARTICLE_TASK_TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})

# Tasks safe to hard-delete (cascade). COMPLETED tasks hold a finalized
# ArticleVersion/Review history the user may want to revisit, so they are
# excluded by design — only the "dead-end" outcomes (FAILED / CANCELLED)
# qualify. This mirrors the UI affordance on the task list which only
# exposes the delete button for these two states.
ARTICLE_TASK_DELETABLE_STATUSES = frozenset({"FAILED", "CANCELLED"})

# Statuses from which a manual retry is permitted. Retry is a re-queue: it
# creates a brand-new TaskRun (run_index + 1) and re-emits ``TASK_RETRIED``
# so the WS feed + the run history show the re-run as a distinct attempt.
# COMPLETED is intentionally excluded — a finished task already produced
# the artefact the user wanted; "retry" there means "make a new task",
# which is exactly what the CreateTask flow is for.
ARTICLE_TASK_RETRYABLE_STATUSES = frozenset({"FAILED", "CANCELLED"})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "DRAFT": frozenset({"QUEUED", "CANCELLED"}),
    "QUEUED": frozenset({"RUNNING", "CANCELLED", "FAILED"}),
    "RUNNING": frozenset({"REFLECTING", "WAITING_REVIEW", "FAILED", "CANCELLED"}),
    "REFLECTING": frozenset({"RUNNING", "WAITING_REVIEW", "FAILED", "CANCELLED"}),
    "WAITING_REVIEW": frozenset({"REWORKING", "COMPLETED", "CANCELLED", "FAILED"}),
    "REWORKING": frozenset({"QUEUED", "FAILED", "CANCELLED"}),
    "COMPLETED": frozenset(),
    # Retry carve-out: a dead-end task can be re-queued by the user without
    # re-creating the whole task record. The retry path always creates a
    # fresh TaskRun (run_index + 1), so historical runs stay queryable.
    "FAILED": frozenset({"QUEUED"}),
    "CANCELLED": frozenset({"QUEUED"}),
}


def assert_can_transition(current: str, target: str) -> None:
    # Self-loop is idempotent ONLY for non-terminal states. Cancelling an
    # already-CANCELLED task, or approving a COMPLETED one, must raise.
    if current == target and current not in ARTICLE_TASK_TERMINAL_STATUSES:
        return
    allowed = ALLOWED_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise IllegalStateTransition(
            f"task cannot transition from {current} to {target}",
            details={"from": current, "to": target, "allowed": sorted(allowed)},
        )


@dataclass
class ArticleTask(AggregateRoot):
    topic: str = ""
    status: str = "DRAFT"
    max_reflection_rounds: int = 2
    web_search_enabled: bool = False
    use_knowledge_base: bool = True
    selected_material_ids: list[uuid.UUID] = field(default_factory=list)
    # 2026-07-29 reversal: a task pins a SPECIFIC style VERSION, not the
    # style group. The drafting pipeline reads the version's `description`
    # directly, so there is no second description field to drift out of
    # sync (this is the structural fix for the B1 silent-empty-style
    # bug class — see plan "AI Optimize + Writing Style Versions",
    # §"Critical B1–B5 silent bugs"). Required: every task must pick a
    # concrete current_version_id at create time; the application layer
    # rejects with 409 if the style has no current version yet.
    style_version_id: uuid.UUID | None = None
    llm_provider_config_id: uuid.UUID | None = None
    score_threshold_pass: int = 90
    # ReAct 分段生成开关。True = draft/rewrite 节点内部循环逐段生成 +
    # 逐段 WS 流式推送,拼完整再给 reflect;False = 一次性输出整篇(默认)。
    # 存 task 字段,返工/retry 自动继承。
    paragraph_mode: bool = False
    # 创作指引 (可选用户提示词, schema 层限 <=200 字)。非必填, 空则不注入
    # system prompt。与 writing_style 平行: draft/reflect/rewrite 每个 actor
    # 的 system prompt 都会拼接。返工/retry 天然继承(随 task 行持久化)。
    writing_guidance: str = ""
    # Phase C / C6 (migration 0029): retrieval mode for this task.
    #
    # True  — default, current behaviour. ``seed_retrieve`` full-fetches
    #         every selected-material chunk into the first HumanMessage
    #         and the retrieval runner returns the no-op note. Suitable
    #         for small/medium scopes where stuffing the corpus is cheap.
    # False — runner uses ``HybridRetriever`` (dense + BM25 → RRF →
    #         BgeReranker) on each retrieval_queries tool call. Required
    #         for R2 (large-project sources) and R3 (topic retrieval
    #         across a directory). Default True so existing runs are
    #         bit-identical post-migration.
    full_inject: bool = True
    created_by: uuid.UUID | None = None
    last_event_at: datetime | None = None

    def __post_init__(self) -> None:
        self._validate_topic(self.topic)
        if not 1 <= self.max_reflection_rounds <= 5:
            raise ValidationError(
                "max_reflection_rounds must be between 1 and 5",
                details={"field": "max_reflection_rounds", "value": self.max_reflection_rounds},
            )
        if not 0 <= self.score_threshold_pass <= 100:
            raise ValidationError(
                "score_threshold_pass must be 0..100",
                details={"field": "score_threshold_pass", "value": self.score_threshold_pass},
            )

    @staticmethod
    def _validate_topic(topic: str) -> None:
        if not isinstance(topic, str) or not (1 <= len(topic) <= 200):
            raise ValidationError(
                "topic must be 1..200 chars",
                details={"field": "topic", "len": 0 if not topic else len(topic)},
            )

    # ----- transition API -----
    def submit_to_queue(self) -> None:
        self.transition_to("QUEUED")

    def start(self) -> None:
        self.transition_to("RUNNING")

    def start_reflection(self) -> None:
        self.transition_to("REFLECTING")

    def finish_reflection(self) -> None:
        # Reflection can return to RUNNING or finalise to WAITING_REVIEW depending on policy.
        # The selector decides via is_last_round().
        self.transition_to("RUNNING")

    def request_review(self) -> None:
        self.transition_to("WAITING_REVIEW")

    def approve(self) -> None:
        self.transition_to("COMPLETED")

    def request_rework(self) -> None:
        self.transition_to("REWORKING")

    def reenter_queue(self) -> None:
        self.transition_to("QUEUED")

    def fail(self, code: str, message: str) -> None:
        self.transition_to("FAILED")

    def cancel(self) -> None:
        self.transition_to("CANCELLED")

    def retry(self) -> None:
        """Re-queue this task so a fresh TaskRun drives it.

        Only callable from ``ARTICLE_TASK_RETRYABLE_STATUSES`` (FAILED /
        CANCELLED). The state machine enforces the source restriction;
        COMPLETED → QUEUED is deliberately not allowed because the user
        already has the artefact — they should create a new task to
        re-run with different inputs.

        The retry does not touch any other field — topic, params,
        style_version/LLM provider, materials, reflection rounds all stay
        intact. The caller is responsible for creating a new TaskRun
        with ``run_index = previous.run_index + 1`` and re-enqueuing
        the worker; this method only flips the status.
        """
        if self.status not in ARTICLE_TASK_RETRYABLE_STATUSES:
            raise IllegalStateTransition(
                f"task in status {self.status} cannot be retried; "
                "only FAILED and CANCELLED tasks are retryable",
                details={
                    "from": self.status,
                    "to": "QUEUED",
                    "allowed": sorted(ARTICLE_TASK_RETRYABLE_STATUSES),
                },
            )
        # ``transition_to`` re-checks against ALLOWED_TRANSITIONS, which
        # we updated to admit FAILED → QUEUED and CANCELLED → QUEUED.
        # The pre-check above gives a friendlier error message when the
        # caller is in COMPLETED — the transition_to path would also
        # raise IllegalStateTransition but with the raw machinery's
        # "no allowed transitions" wording.
        self.transition_to("QUEUED")

    def delete(self) -> None:
        """Mark this task as cleared-for-deletion before the repo cascade runs.

        Hard delete is reserved for tasks whose outcome is unambiguously a
        dead-end (``FAILED`` / ``CANCELLED``). COMPLETED tasks are kept on
        purpose — they hold finalized ArticleVersions + Reviews that the
        user can still revisit from the detail page. Anything still in
        motion (``DRAFT``, ``QUEUED``, ``RUNNING`` …) must be cancelled
        first, not deleted, otherwise in-flight worker state would race
        against the cascade.

        Raises ``IllegalStateTransition`` (409) when the task is in any
        non-deletable state. The persistence layer never sees a
        ``delete()``-cleared task in an illegal state because the handler
        raises before reaching the repo.
        """
        if self.status not in ARTICLE_TASK_DELETABLE_STATUSES:
            raise IllegalStateTransition(
                f"task in status {self.status} cannot be hard-deleted; "
                "only FAILED and CANCELLED tasks are deletable",
                details={
                    "from": self.status,
                    "to": "DELETED",
                    "allowed": sorted(ARTICLE_TASK_DELETABLE_STATUSES),
                },
            )

    def transition_to(self, target: str, *, expected_from: Iterable[str] | None = None) -> None:
        if expected_from is not None and self.status not in expected_from:
            raise IllegalStateTransition(
                f"task expected_from={[s for s in expected_from]} but in {self.status}",
                details={"from": self.status, "expected_from": list(expected_from), "to": target},
            )
        assert_can_transition(self.status, target)
        self.status = target

    @property
    def is_terminal(self) -> bool:
        return self.status in ARTICLE_TASK_TERMINAL_STATUSES
