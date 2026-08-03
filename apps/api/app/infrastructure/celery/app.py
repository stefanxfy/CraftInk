"""Celery factory — single application object used by CLI + worker + beat."""
from __future__ import annotations

from celery import Celery, signals

from app.core.settings import get_settings


def create_celery() -> Celery:
    settings = get_settings()
    app = Celery(
        "craftink",
        broker=settings.celery_broker_url,
        backend=settings.celery_result_backend,
        include=[
            "app.worker.tasks.run_task",
            "app.worker.tasks.import_material",
            # Self-evolving style: diagnose_style_run must be imported on worker
            # boot or the broker delivers it as an "unregistered task" and
            # discards it. The fan-out tests stub send_task, so they cannot
            # catch a missing include entry — it ships silently.
            "app.worker.tasks.diagnose_style",
            # 发布到平台 (微信): render/beautify/publish 三个 task 必须 worker boot
            # 时 import, 否则 broker 当 "unregistered task" 丢弃。同 diagnose_style
            # 陷阱 —— send_task 在单测被 stub, 掩盖 missing include (ships silently)。
            "app.worker.tasks.publish",
            # Importing the signals module registers the task_postrun +
            # task_failure handlers via @celery_app.signal.connect. Without
            # this entry the worker boots but no usage capture happens.
            "app.worker.celery_signals",
        ],
    )
    app.conf.update(
        task_default_queue="craftink.default",
        task_queues_dispatch={
            "craftink.default": {"routing_key": "craftink.default"},
        },
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_default_priority=5,
        task_ignore_result=False,
        broker_connection_retry_on_startup=True,
        broker_heartbeat=15,
        result_expires=24 * 60 * 60,
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        timezone="UTC",
        enable_utc=True,
    )
    return app


celery_app = create_celery()


@signals.worker_ready.connect
def _on_worker_ready(sender, **kwargs) -> None:  # noqa: ARG001
    from loguru import logger

    logger.info("CraftInk worker ready: queues={}", sender.app.conf.task_default_queue)
    # Best-effort prompt cache warm-up. Worker children run their first
    # task in a fresh event loop, so we cannot ``await`` here — we
    # open a brand-new loop and load synchronously. Failure is
    # non-fatal: the cache falls back to the registry defaults and
    # admin edits are picked up on the next worker boot.
    try:
        import asyncio

        from app.infrastructure.db.session import async_session_factory
        from app.infrastructure.prompts.cache import cache as prompt_cache

        async def _warm() -> int:
            # ``async_session_factory`` is a function returning an
            # ``async_sessionmaker`` — call it again to get an
            # ``AsyncSession`` (see app/main.py for the same fix).
            _factory = async_session_factory()
            async with _factory() as session:
                return await prompt_cache.load(session=session)

        count = asyncio.run(_warm())
        logger.info("CraftInk worker: prompt cache warm-loaded ({} entries)", count)
    except Exception as exc:  # noqa: BLE001 — never block worker boot
        logger.warning("CraftInk worker: prompt cache warm-up failed: {}", exc)


@signals.task_failure.connect
def _on_task_failure(task_id, exception, traceback, einfo, sender=None, **kwargs) -> None:  # noqa: ARG001
    from loguru import logger

    logger.error("task failed: id={} ex={}", task_id, exception)
