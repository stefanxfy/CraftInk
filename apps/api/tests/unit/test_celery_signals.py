"""Unit tests for ``app.worker.celery_signals`` (US4 / T097a).

Drives the registered Celery signal handlers with a fake sender that
mimics a ``Task`` instance. Verifies:

- ``task_postrun`` records each entry when ``result.usage`` is present
- ``task_postrun`` no-ops when usage is absent / run_id is missing
- ``task_postrun`` skips non-SUCCESS states
- ``task_failure`` only logs (no usage rows)

Deferred to the batch test run: pytest execution.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.worker import celery_signals


# ------------------------------------------------------------------
# Fakes
# ------------------------------------------------------------------


@dataclass
class FakeRequest:
    state: str = "SUCCESS"
    id: str = "celery-task-id-abc"


@dataclass
class FakeSender:
    name: str = "app.worker.tasks.run_task.run_task_run"
    request: FakeRequest = field(default_factory=FakeRequest)
    result: Any = None


class FakeRecorder:
    def __init__(self) -> None:
        self.records: list[Any] = []
        self.normalize_calls: list[dict] = []

    def normalize(self, **kwargs) -> Any:
        self.normalize_calls.append(kwargs)
        # Return a stub UsageMetric-like object that recorder.record accepts.
        from app.domain.task.usage_metric import UsageMetric

        return UsageMetric(
            run_id=kwargs["run_id"],
            provider_name=kwargs.get("provider_name", "openai"),
            model_name=kwargs.get("model_name", ""),
            prompt_tokens=int((kwargs.get("response") or {}).get("usage", {}).get("prompt_tokens") or 0),
            completion_tokens=int((kwargs.get("response") or {}).get("usage", {}).get("completion_tokens") or 0),
        )

    async def record(self, metric) -> None:
        self.records.append(metric)


@pytest.fixture
def fake_recorder():
    rec = FakeRecorder()
    celery_signals.set_recorder_factory(lambda: rec)
    yield rec
    celery_signals.set_recorder_factory(None)  # cleanup


def _args_kwargs(task_id: str = "task-uuid", run_id: str = "run-uuid"):
    return (task_id, run_id), {}


# ------------------------------------------------------------------
# task_postrun — happy paths
# ------------------------------------------------------------------


def test_postrun_records_each_usage_entry(fake_recorder: FakeRecorder) -> None:
    sender = FakeSender(
        result={
            "status": "WAITING_REVIEW",
            "provider": "openai",
            "usage": [
                {"usage": {"prompt_tokens": 10, "completion_tokens": 5}, "elapsed_ms": 200},
                {"usage": {"prompt_tokens": 1, "completion_tokens": 2}, "elapsed_ms": 50},
            ],
        }
    )
    args, kwargs = _args_kwargs(run_id=str(uuid.uuid4()))
    celery_signals._on_task_postrun(sender=sender, task_id="cel-1", args=args, kwargs=kwargs)

    assert len(fake_recorder.records) == 2
    assert len(fake_recorder.normalize_calls) == 2
    # Verify the run_id on the recorder matches what came from the args.
    expected_run_id = uuid.UUID(args[1])
    assert fake_recorder.records[0].run_id == expected_run_id


def test_postrun_picks_run_id_from_args(fake_recorder: FakeRecorder) -> None:
    run_id_str = str(uuid.uuid4())
    sender = FakeSender(result={"status": "DONE", "usage": [{"usage": {"prompt_tokens": 1}}]})
    celery_signals._on_task_postrun(sender=sender, task_id="cel-1", args=("tid", run_id_str), kwargs={})
    assert len(fake_recorder.normalize_calls) == 1
    assert fake_recorder.normalize_calls[0]["run_id"] == uuid.UUID(run_id_str)


def test_postrun_picks_run_id_from_kwargs(fake_recorder: FakeRecorder) -> None:
    run_id_str = str(uuid.uuid4())
    sender = FakeSender(result={"status": "DONE", "usage": [{"usage": {"prompt_tokens": 1}}]})
    celery_signals._on_task_postrun(sender=sender, task_id="cel-1", args=("tid",), kwargs={"run_id": run_id_str})
    assert fake_recorder.normalize_calls[0]["run_id"] == uuid.UUID(run_id_str)


# ------------------------------------------------------------------
# task_postrun — negative paths
# ------------------------------------------------------------------


def test_postrun_no_usage_is_noop(fake_recorder: FakeRecorder) -> None:
    sender = FakeSender(result={"status": "WAITING_REVIEW"})  # no usage key
    celery_signals._on_task_postrun(sender=sender, task_id="cel-1", args=("tid", str(uuid.uuid4())), kwargs={})
    assert fake_recorder.records == []
    assert fake_recorder.normalize_calls == []


def test_postrun_failure_state_does_not_record(fake_recorder: FakeRecorder) -> None:
    """task_postrun fires on both success + failure. Failure path
    lacks a coherent provider response shape — skip."""
    sender = FakeSender(
        request=FakeRequest(state="FAILURE"),
        result={"status": "FAILED", "usage": [{"usage": {"prompt_tokens": 99}}]},
    )
    celery_signals._on_task_postrun(sender=sender, task_id="cel-1", args=("tid", str(uuid.uuid4())), kwargs={})
    assert fake_recorder.records == []


def test_postrun_non_dict_result_is_noop(fake_recorder: FakeRecorder) -> None:
    sender = FakeSender(result="not a dict")
    celery_signals._on_task_postrun(sender=sender, task_id="cel-1", args=("tid", str(uuid.uuid4())), kwargs={})
    assert fake_recorder.records == []


def test_postrun_no_run_id_skips(fake_recorder: FakeRecorder) -> None:
    sender = FakeSender(result={"status": "DONE", "usage": [{"usage": {"prompt_tokens": 1}}]})
    # No run_id anywhere — args empty, kwargs empty.
    celery_signals._on_task_postrun(sender=sender, task_id="cel-1", args=(), kwargs={})
    assert fake_recorder.records == []


def test_postrun_bad_run_id_skips(fake_recorder: FakeRecorder) -> None:
    sender = FakeSender(result={"status": "DONE", "usage": [{"usage": {"prompt_tokens": 1}}]})
    celery_signals._on_task_postrun(sender=sender, task_id="cel-1", args=("tid", "not-a-uuid"), kwargs={})
    assert fake_recorder.records == []


def test_postrun_no_recorder_factory_is_safe() -> None:
    celery_signals.set_recorder_factory(None)
    sender = FakeSender(result={"status": "DONE", "usage": [{"usage": {"prompt_tokens": 1}}]})
    # Should log a debug and return — no raise.
    celery_signals._on_task_postrun(sender=sender, task_id="cel-1", args=("tid", str(uuid.uuid4())), kwargs={})


# ------------------------------------------------------------------
# task_failure
# ------------------------------------------------------------------


def test_failure_signal_does_not_record(fake_recorder: FakeRecorder) -> None:
    sender = FakeSender(request=FakeRequest(state="FAILURE"), result=RuntimeError("boom"))
    celery_signals._on_task_failure(task_id="cel-1", exception=RuntimeError("boom"), sender=sender)
    assert fake_recorder.records == []
