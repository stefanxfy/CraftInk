"""Celery signal handlers — usage capture + failure logging (T097a + T097).

Why signal-based (vs. wrapping each task):
- Single hook for every ``run_task_run`` invocation (and future worker
  tasks) without sprinkling ``try/finally`` boilerplate.
- Centralises the ``usage_payload`` extraction contract: a worker
  task returns ``{"status": "...", "usage": [{...provider_response...}]}``
  and this module persists each entry through ``SQLUsageRecorder``.

Failure path (``task_failure``):
- Log a structured warning so the operator can chase the run via
  ``task_runs.celery_task_id`` (Step 1) — full error already lives on
  the TaskRun via the command handler that called this Celery task.

This module is **imported for side effects** — the ``@signal.connect``
decorators below register handlers on ``celery_app`` at module-import
time. Add to ``celery_app.conf.include`` or import from the worker
entrypoint so the registration actually fires in the worker process.
"""
from __future__ import annotations

import uuid
from typing import Any

from loguru import logger
from celery import signals as celery_signals_module

from app.adapters.infrastructure.usage_recorder import SQLUsageRecorder
from app.infrastructure.celery.app import celery_app


# Module-level lazy holder so tests can patch the recorder factory
# without rewriting the signal handlers themselves.
_recorder_factory = None  # type: ignore[var-annotated]


def set_recorder_factory(factory) -> None:
    """Override the recorder factory (test seam).

    The factory is ``Callable[[], SQLUsageRecorder]`` and is expected
    to manage its own session lifecycle. For production this opens a
    fresh ``AsyncSession`` against the worker's bound engine.
    """
    global _recorder_factory
    _recorder_factory = factory


def _resolve_run_id(sender, task_args: tuple, task_kwargs: dict) -> uuid.UUID | None:
    """Pull a ``run_id`` out of the task invocation.

    ``run_task_run(self, task_id, run_id)`` puts ``run_id`` in args[1].
    We try kwargs first (a future signature might pass it as kwarg),
    then positional."""
    if "run_id" in task_kwargs:
        try:
            return uuid.UUID(str(task_kwargs["run_id"]))
        except (TypeError, ValueError):
            return None
    if len(task_args) >= 2:
        try:
            return uuid.UUID(str(task_args[1]))
        except (TypeError, ValueError):
            return None
    return None


def _record_usage_sync(run_id: uuid.UUID, provider_name: str, payload: dict) -> None:
    """Persist one ``UsageMetric`` row. Runs the recorder's async
    ``record`` against a fresh event loop so we don't block the
    Celery worker thread. Best-effort: errors are logged and dropped."""
    if _recorder_factory is None:
        logger.debug(
            "celery_signals: no recorder factory registered; usage for run={} dropped",
            run_id,
        )
        return
    import asyncio

    async def _go() -> None:
        recorder = _recorder_factory()
        metric = recorder.normalize(
            run_id=run_id,
            provider_name=provider_name,
            response=payload,
            elapsed_ms=int(payload.get("elapsed_ms") or 0),
            model_name=str(payload.get("model") or ""),
        )
        await recorder.record(metric)

    try:
        asyncio.run(_go())
    except Exception as exc:  # noqa: BLE001
        # Never let signal-side failures crash the worker; the run
        # itself has already finished by this point.
        logger.warning(
            "celery_signals: failed to record usage for run={}: {}",
            run_id,
            exc,
        )


@celery_signals_module.task_postrun.connect
def _on_task_postrun(sender=None, task_id=None, task=None, args=None, kwargs=None, **extra) -> None:
    """``task_postrun`` fires on both success and failure (Celery §
    Signals). We persist usage only when ``sender.result`` carries the
    ``usage`` list — the T045 / Step-6 worker stub does not yet emit
    one, so this is a no-op until T112 / Step-6 wires usage payload.

    `state` may be 'SUCCESS' or 'FAILURE'; we record only on SUCCESS
    because failure paths lack a coherent provider response shape.
    """
    if sender is None:
        return
    result = getattr(sender, "result", None)
    if not isinstance(result, dict):
        return
    state = str(getattr(sender.request, "state", "") or "")
    if state and state != "SUCCESS":
        return

    usage = result.get("usage")
    if not usage:
        return

    run_id = _resolve_run_id(sender, tuple(args or ()), dict(kwargs or {}))
    if run_id is None:
        logger.warning("celery_signals: usage payload but no run_id for task={}", task_id)
        return

    provider_name = str(result.get("provider") or "openai")
    for entry in usage:
        if not isinstance(entry, dict):
            continue
        _record_usage_sync(run_id, provider_name, entry)


@celery_signals_module.task_failure.connect
def _on_task_failure(task_id=None, exception=None, traceback=None, einfo=None, sender=None, **extra) -> None:
    """Failure logging only. The task may not have produced a usable
    usage payload (and we don't want to manufacture a fake one to
    placate the dashboard) — operators should pivot off the
    ``task_runs.celery_task_id`` join with the broker."""
    logger.error(
        "celery task failure: id={} task={} ex={}",
        task_id,
        getattr(sender, "name", "?") if sender else "?",
        exception,
    )


@celery_signals_module.worker_process_init.connect
def _on_worker_process_init(**kwargs) -> None:
    """Per-child bootstrap that runs once after fork, before any task.

    Two responsibilities:
    1. Flip the ``CRAFTINK_CELERY_WORKER=1`` env flag so the lazy
       ``get_engine()`` in this child constructs an ``AsyncEngine`` with
       ``poolclass=NullPool``. This is what prevents the
       ``Future attached to a different loop`` crash that surfaces when a
       worker task opens a session after a previous ``asyncio.run`` has
       already closed its event loop.
    2. Synchronously dispose any engine state inherited from the parent
       process (e.g. if the parent opened a session during startup or
       while registering signals). The child must not reuse those
       sockets — they live in a different process address space now.
    """
    from app.core.runtime import _CELERY_WORKER_ENV
    import os

    os.environ[_CELERY_WORKER_ENV] = "1"
    try:
        from app.infrastructure.db.session import dispose_engine_sync

        dispose_engine_sync()
    except Exception:  # noqa: BLE001 — bootstrap must never crash the worker
        logger.exception("worker_process_init: dispose_engine_sync failed")
    # Mirror the DB disposal for the redis singleton: a client the parent
    # process may have opened (e.g. a health probe) is bound to a loop that
    # doesn't exist in this child. We can't ``await aclose()`` post-fork (no
    # running loop), so just drop the reference — ``get_redis()`` builds a
    # fresh, current-loop-bound client on first use (worker mode = per-call
    # new). Belt-and-braces: worker mode never reads ``_CLIENT`` anyway.
    try:
        from app.infrastructure.redis import client as _redis_client_mod

        _redis_client_mod._CLIENT = None
    except Exception:  # noqa: BLE001
        logger.exception("worker_process_init: redis _CLIENT reset failed")
    logger.info("worker_process_init: worker flag set, db engine + redis client disposed")


__all__ = ["set_recorder_factory"]
