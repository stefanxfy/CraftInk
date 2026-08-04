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
            # Phase B: reimport_all_materials is dispatched via send_task
            # by the reimport admin endpoint. Without this include entry
            # the worker silently drops "unregistered task" deliveries —
            # same trap as the publish tasks above.
            "app.worker.tasks.reimport_all",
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


@signals.worker_process_init.connect
def _on_worker_process_init(sender=None, **kwargs) -> None:  # noqa: ARG001
    """Phase B: pre-load bge-m3 embedder + bge-reranker at worker boot.

    Why this signal (not ``worker_ready``)
    --------------------------------------
    ``worker_ready`` fires once per worker process, like we want — but it
    fires from the worker main process, and any subsequent ``fork`` splits
    children OFF that loaded memory. The children then either share the
    mapped pages (copy-on-write, OK) or have to reload on first task
    (worse — first embed call then takes ~30s for the FlagEmbedding
    registry import).
    ``worker_process_init`` fires **after fork** in each child, so the
    load is local to the child and the first task sees a warm model.

    Why pre-load at all (instead of lazy)
    -------------------------------------
    The first embed task getting dispatched to a worker that hasn't
    loaded yet loses ~60s of the per-task timeout (B0 bench: model
    import ≈ 30s, first encode ≈ 0.5s). Better to pay once at boot
    and let the worker own its model state for its lifetime.

    Failure is non-fatal: the worker still comes up; the first task that
    needs embedding will hit the B3 RuntimeError on missing embedder
    register a clear log line, and load the model anyway via the lazy
    path inside ``BgeM3Embedder``. This mirrors the prompt-cache warm-up
    pattern in ``_on_worker_ready`` above.

    The API process never reaches this signal — it stays light until
    the first ``embed()`` call (lazy load inside ``BgeM3Embedder``),
    per [docs/knowledge-base-rag-tech-selection.md §5.5](../docs/knowledge-base-rag-tech-selection.md).

    Note: this handler uses ``logging.getLogger(__name__)`` (stdlib)
    rather than loguru. The Celery worker process configures stdlib
    logging, but does NOT pipe loguru to stderr — so loguru messages
    from this signal would silently disappear. Stdlib logging shows up
    in the worker's --loglevel output immediately.
    """
    import logging

    log = logging.getLogger(__name__)

    try:
        from app.adapters.knowledge.bge_m3_embedder import BgeM3Embedder
        from app.adapters.knowledge.embedding_service import EmbeddingService
        from app.adapters.retrieval.bge_reranker import BgeReranker, set_default as set_default_reranker

        embedder = BgeM3Embedder()
        # Eagerly trigger the lazy load so the first task sees a warm model.
        embedder._ensure_model()  # noqa: SLF001 — intentional, it's the warm-up call
        EmbeddingService.set_default(embedder)
        log.info(
            "CraftInk worker[pid=%s]: bge-m3 embedder ready (model=%s, dim=%d)",
            __import__("os").getpid(),
            embedder.model_name,
            embedder.dimension,
        )

        # Reranker is heavier and only needed for retrieval. We install
        # the instance but do NOT eagerly load — BgeReranker will
        # lazy-load on first rerank() call. Saves ~2GB RSS on workers
        # that only do import tasks (no retrieval). The shared instance
        # means the lazy load is amortised across tasks.
        set_default_reranker(BgeReranker())
        log.info(
            "CraftInk worker[pid=%s]: bge-reranker registered (lazy load)",
            __import__("os").getpid(),
        )
    except Exception as exc:  # noqa: BLE001 — never block worker boot
        log.warning(
            "CraftInk worker[pid=%s]: bge-m3 / bge-reranker pre-load failed: %s — "
            "models will lazy-load on first use",
            __import__("os").getpid(),
            exc,
            exc_info=True,
        )
