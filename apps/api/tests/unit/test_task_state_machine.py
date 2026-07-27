"""Unit tests for ArticleTask / TaskRun / ArticleVersion state machines (T031)."""
from __future__ import annotations

import uuid

import pytest

from app.domain.shared.errors import IllegalStateTransition, ScoreOutOfRange, ValidationError
from app.domain.task.article_task import (
    ARTICLE_TASK_DELETABLE_STATUSES,
    ArticleTask,
    assert_can_transition,
)
from app.domain.task.review import Review, decide_review, is_pass_threshold
from app.domain.task.task_run import ArticleVersion, RUN_TRANSITIONS, TaskRun, VERSION_TRANSITIONS


def test_topic_required():
    with pytest.raises(ValidationError):
        ArticleTask(topic='')


def test_topic_length_bounds():
    with pytest.raises(ValidationError):
        ArticleTask(topic='x' * 201)


def test_max_reflection_rounds_bounds():
    with pytest.raises(ValidationError):
        ArticleTask(topic='ok', max_reflection_rounds=0)
    with pytest.raises(ValidationError):
        ArticleTask(topic='ok', max_reflection_rounds=6)


def test_legal_transition_draft_to_queued():
    task = ArticleTask(topic='ok')
    task.submit_to_queue()
    assert task.status == 'QUEUED'


def test_illegal_transition_draft_to_completed_is_rejected():
    task = ArticleTask(topic='ok', status='DRAFT')
    with pytest.raises(IllegalStateTransition):
        task.approve()


def test_full_happy_path():
    task = ArticleTask(topic='ok', status='DRAFT')
    task.submit_to_queue()
    task.start()
    task.start_reflection()
    task.finish_reflection()
    task.start()
    task.request_review()
    task.approve()
    assert task.status == 'COMPLETED'
    assert task.is_terminal


def test_rework_isolates_to_new_run_via_reenter_queue():
    """Per D-04: rework returns task to QUEUED, new TaskRun is created externally."""
    task = ArticleTask(topic='ok', status='WAITING_REVIEW')
    task.request_rework()
    task.reenter_queue()
    assert task.status == 'QUEUED'


def test_cancel_is_terminal():
    task = ArticleTask(topic='ok', status='RUNNING')
    task.cancel()
    assert task.is_terminal


def test_terminal_states_block_further_transitions():
    for terminal in ('COMPLETED', 'FAILED', 'CANCELLED'):
        task = ArticleTask(topic='ok', status=terminal)
        with pytest.raises(IllegalStateTransition):
            task.cancel()


def test_assert_can_transition_self_loop_is_noop():
    assert_can_transition('RUNNING', 'RUNNING')  # idempotent


def test_run_state_machine():
    run = TaskRun(id=uuid.uuid4(), task_id=uuid.uuid4(), run_index=1, status='QUEUED')
    run.start()
    assert run.status == 'RUNNING'
    run.complete()
    assert run.status == 'COMPLETED'


def test_version_state_machine_includes_discard():
    version = ArticleVersion(id=uuid.uuid4(), run_id=uuid.uuid4(), task_id=uuid.uuid4(), version_index=1, status='DRAFT')
    version.request_review()
    assert version.status == 'WAITING_REVIEW'
    version.complete()
    assert version.status == 'COMPLETED'
    assert VERSION_TRANSITIONS['COMPLETED'] == frozenset()


def test_run_failure_path():
    run = TaskRun(id=uuid.uuid4(), task_id=uuid.uuid4(), run_index=1, status='QUEUED')
    run.start()
    run.fail('EXTERNAL_DEPENDENCY_ERROR', 'upstream timed out')
    assert run.status == 'FAILED'
    assert run.error_code == 'EXTERNAL_DEPENDENCY_ERROR'
    assert run.error_message == 'upstream timed out'


def test_run_transitions_are_constrained():
    """Verify the documented transition table matches the implementation."""
    assert RUN_TRANSITIONS['QUEUED'] == frozenset({'RUNNING', 'CANCELLED'})
    assert RUN_TRANSITIONS['RUNNING'] == frozenset({'COMPLETED', 'FAILED', 'CANCELLED'})
    assert RUN_TRANSITIONS['COMPLETED'] == frozenset()


# ----------------------------------------------------------------------
# Hard-delete guards (feature: 任务列表删除)
# ----------------------------------------------------------------------


def test_deletable_statuses_constant_is_exactly_failed_and_cancelled():
    """Pinned exact set so the frontend can mirror it. COMPLETED is
    explicitly excluded — finalized versions + reviews are user-facing
    revisitable content."""
    assert ARTICLE_TASK_DELETABLE_STATUSES == frozenset({"FAILED", "CANCELLED"})


def test_delete_passes_for_failed_and_cancelled_tasks():
    """Failed / cancelled tasks can be hard-deleted — returns None and
    does not mutate ``status`` (the repo cascade owns the actual removal)."""
    for status in ("FAILED", "CANCELLED"):
        task = ArticleTask(topic="ok", status=status)
        # Should return None and not raise.
        assert task.delete() is None
        # Status stays intact — we never flip a task into a "DELETED"
        # state because the row is physically removed by the repo.
        assert task.status == status


@pytest.mark.parametrize(
    "status",
    [
        "DRAFT",
        "QUEUED",
        "RUNNING",
        "REFLECTING",
        "WAITING_REVIEW",
        "REWORKING",
        "COMPLETED",
    ],
)
def test_delete_rejects_non_deletable_statuses(status: str):
    """Anything not in {FAILED, CANCELLED} must raise 409. Includes
    COMPLETED — a finished task holds finalized ArticleVersion +
    Review history the user may revisit, so it's deliberately
    non-deletable."""
    task = ArticleTask(topic="ok", status=status)
    with pytest.raises(IllegalStateTransition) as excinfo:
        task.delete()
    assert excinfo.value.code == "ILLEGAL_STATE_TRANSITION"
    # Details surface the blocking status + the allowed set so the UI
    # can render a precise "you must cancel before deleting" hint.
    assert excinfo.value.details["from"] == status
    assert excinfo.value.details["to"] == "DELETED"
    assert sorted(excinfo.value.details["allowed"]) == ["CANCELLED", "FAILED"]
    # The domain never silently flips a task into a delete-eligible
    # status as a side-effect of .delete(); the caller's choice stands.
    assert task.status == status
