"""FastAPI application entry point (T020).

Architecture:
    - Lifespan wires DB engine, redis, object storage + Celery health probes.
    - Routes are mounted under /v1.
    - WebSocket is exposed at /ws/tasks/{task_id}?token=... (independent router).
    - Error middleware emits the contract's `{"error": {...}}` shape uniformly.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.adapters.http.errors import DomainErrorHandler, ValidationErrorHandler
from app.adapters.http.middleware.cors import AsgiCorsMiddleware
from app.adapters.http.middleware.request_id import RequestIdMiddleware
from app.adapters.http.middleware.security_headers import SecurityHeadersMiddleware
from app.adapters.http.router import build_api_router
from app.adapters.http.ws import router as ws_router
from app.core.settings import get_settings
from app.domain.shared.errors import DomainError
from app.infrastructure.celery.app import celery_app
from app.infrastructure.db.session import dispose_engine
from app.infrastructure.redis.client import shutdown as shutdown_redis
from app.observability.health import default_health_check
from app.observability.log_redaction import RedactingFilter, install_redacting_filter
from app.observability.metrics import install_fastapi_middleware, render_metrics
from app.observability.sentry import init_sentry

logger = logging.getLogger(__name__)


def _configure_root_logging(log_level: str) -> None:
    """Apply ``log_level`` to the root logger and ensure it has a handler.

    Idempotent: re-runs only lower/raise the level and never stack handlers,
    so calling from the app factory plus tests is safe.

    The handler is also given a :class:`RedactingFilter`. ``install_redacting_filter``
    attaches its filter to the root *logger*, but Python's logging only runs
    logger-level filters on the logger that *emits* the record — records
    emitted by child loggers (``app.adapters.llm.*``, etc.) propagate to root
    for *handler* lookup but skip root's logger filters. Attaching the filter
    to the handler covers every record that flows through it regardless of
    origin, which is the only way to guarantee API keys never reach stdout.
    """
    level = getattr(logging, str(log_level).upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )
        handler.addFilter(RedactingFilter())
        root.addHandler(handler)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logger.info("Starting CraftInk API in %s mode", settings.env)
    # Cross-process WS fan-out: tail Redis pub/sub for task events and
    # re-publish onto the in-process bus WSHub subscribes to. Without this,
    # events emitted by the Celery worker never reach the web process's open
    # WebSocket connections (the "must refresh to see WAITING_REVIEW" bug).
    # Failure to start is non-fatal: live WS degrades to REST/refresh; the
    # DB event store + ``?since=N`` replay remain authoritative.
    bridge = None
    if settings.events_redis_enabled:
        from app.infrastructure.events.publisher import publisher as local_bus
        from app.infrastructure.events.redis_bus import RedisEventBridge

        bridge = RedisEventBridge(local_bus=local_bus)
        try:
            await bridge.start()
            app.state.event_bridge = bridge
            logger.info("Redis event bridge started (cross-process WS fan-out)")
        except Exception as exc:  # noqa: BLE001 — must not block startup
            logger.warning("Redis event bridge failed to start (live WS degraded): %s", exc)
            bridge = None

    # Prompt cache — load every ``prompt.*`` row from ``system_config``
    # into the in-process dict. Failures are non-fatal: the cache falls
    # back to the registry defaults and admin edits land on the next
    # successful boot. Mirrors the Redis-bridge try/except shape above.
    from app.infrastructure.db.session import async_session_factory
    from app.infrastructure.prompts.cache import cache as prompt_cache

    try:
        # NOTE: ``async_session_factory`` is a *function* returning an
        # ``async_sessionmaker``; you must CALL it again to get an
        # ``AsyncSession``. Writing ``async with async_session_factory()``
        # (async-with on the maker itself) raises TypeError and was
        # silently swallowed by the except below — leaving the cache
        # empty on every boot, so admin edits appeared lost after a
        # restart. See health.py's ``ping_db`` for the correct shape.
        _prompt_factory = async_session_factory()
        async with _prompt_factory() as _prompt_session:
            await prompt_cache.load(session=_prompt_session)
        app.state.prompt_cache = prompt_cache
    except Exception as exc:  # noqa: BLE001 — cache failure must not block startup
        logger.warning(
            "prompt cache load failed (using registry defaults until next boot): %s",
            exc,
        )

    # Phase B / B5: register the bge-m3 embedder with ``EmbeddingService``.
    # The worker process does this via ``worker_process_init``; the API
    # process must do the equivalent here or ``EmbeddingService()`` raises
    # RuntimeError when an HTTP endpoint lazily instantiates the service
    # (e.g. ``GET /v1/materials/search`` -> ``SearchMaterialQuery``). We
    # mirror the worker's try/except shape: failure is non-fatal — the API
    # can still serve non-search endpoints, and the embedder can lazy-load
    # on first use via ``BgeM3Embedder._ensure_model()`` if needed later.
    # ``HF_HUB_OFFLINE=1`` should be set in the API env too when running
    # with a pre-populated cache (see worker invocation).
    try:
        from app.adapters.knowledge.bge_m3_embedder import BgeM3Embedder
        from app.adapters.knowledge.embedding_service import EmbeddingService

        embedder = BgeM3Embedder()
        embedder._ensure_model()  # noqa: SLF001 — eager warm so first request is fast
        EmbeddingService.set_default(embedder)
        logger.info(
            "API startup: bge-m3 embedder registered (model=%s, dim=%d)",
            embedder.model_name,
            embedder.dimension,
        )
    except Exception as exc:  # noqa: BLE001 — embedder init must not block startup
        logger.warning(
            "API startup: bge-m3 embedder registration failed (search endpoints "
            "will lazy-load or 500): %s",
            exc,
            exc_info=True,
        )

    try:
        yield
    finally:
        logger.info("Shutting down CraftInk API")
        if bridge is not None:
            try:
                await bridge.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Redis event bridge stop failed: %s", exc)
        await dispose_engine()
        await shutdown_redis()


def create_app() -> FastAPI:
    settings = get_settings()
    # T158: Sentry init must run BEFORE FastAPI is constructed so the
    # FastAPI integration patches the right ASGI flow. No-op when
    # ``SENTRY_DSN`` is empty.
    init_sentry()
    app = FastAPI(
        title="CraftInk API",
        version="0.1.0",
        docs_url="/docs" if settings.env != "production" else None,
        redoc_url="/redoc" if settings.env != "production" else None,
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # T154: scrub API keys / bearer tokens out of log records before any
    # handler (uvicorn, sqlalchemy, sentry, ...) sees them. Idempotent
    # so calling from app factory + tests is safe.
    install_redacting_filter()

    # Configure the ROOT logger so application code under ``app.*`` actually
    # emits at the configured level. Without this root stays at Python's
    # default (WARNING, lastResort handler) and every ``logger.info()`` in
    # provider/handler code is silently dropped — the app's own logs never
    # reach the uvicorn console. uvicorn's dictConfig only wires the
    # ``uvicorn``/``uvicorn.access`` loggers, leaving root untouched, so we
    # must set the level + attach a handler ourselves. The redaction filter
    # installed above is attached to root, so this handler inherits it.
    _configure_root_logging(settings.log_level)

    # LLM-call audit log — independent file sink so payload bloat doesn't
    # drown the application log. Failure to create the file is non-fatal:
    # ops still get the console log, just no per-call dump. The callback
    # itself is attached at each ``ainvoke`` call site (in ``invoke_structured``
    # + ``ExtractStyleHandler._invoke_llm``) — we don't attach it at the
    # model factory, so the connectivity probe and the deterministic stand-in
    # are excluded by construction.
    try:
        from pathlib import Path

        from app.observability.llm_call_logger import install_llm_call_logger

        install_llm_call_logger(log_path=Path("var/log/llm-calls.log"))
    except Exception as exc:  # noqa: BLE001 — audit log must never block startup
        logger.warning("LLM call logger install failed: %s", exc)

    # LLM HTTP audit log — sibling of ``llm-calls.log`` but at the HTTPX
    # transport boundary. Captures the true bytes sent and received
    # (including vendor-specific ``extra_body.thinking.type`` that the
    # LangChain-callback layer cannot see). The instrumented AsyncClient
    # is wired at the model factory via ``build_chat_model(http_async_client=...)``
    # so every wire HTTP call goes through our hooks. The connectivity
    # probe explicitly opts out with ``skip_http_log=True`` so its 4-token
    # "ping" doesn't pollute the file. Independent sink so the ~50–200 KB
    # wire payloads don't drown the application log.
    try:
        from pathlib import Path

        from app.observability.llm_http_logger import install_llm_http_logger

        install_llm_http_logger(log_path=Path("var/log/llm-http.log"))
    except Exception as exc:  # noqa: BLE001 — audit log must never block startup
        logger.warning("LLM HTTP logger install failed: %s", exc)

    # Cross-cutting middleware.
    # Pure-ASGI CORS (NOT Starlette's BaseHTTPMiddleware-based CORSMiddleware):
    # it wraps `send` so CORS headers are attached to EVERY response, incl. 500s
    # produced on the exception path. Without this a backend error surfaces in
    # the browser as a misleading "No CORS header" error (encode/starlette#1175).
    app.add_middleware(
        AsgiCorsMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_headers=["*"],
    )
    app.add_middleware(RequestIdMiddleware)
    # T154: CSP / HSTS / X-Frame / Permissions-Policy. Pure-ASGI so it
    # composes cleanly with the CORS send-wrapper above.
    app.add_middleware(SecurityHeadersMiddleware)
    install_fastapi_middleware(app)

    # Errors → uniform shape.
    # Register DomainError BEFORE RequestValidationError so domain violations
    # always produce a 4xx with the canonical envelope (BUG-FE-2: previously
    # we registered DomainErrorHandler for ValueError, which silently fell
    # through and the generic 500 handler rendered ConflictError as 500).
    app.add_exception_handler(DomainError, DomainErrorHandler())
    app.add_exception_handler(RequestValidationError, ValidationErrorHandler())
    app.add_exception_handler(ValueError, DomainErrorHandler())

    # Routers
    app.include_router(build_api_router(), prefix="/v1")
    app.include_router(ws_router, prefix="/ws")

    # ---- Operational endpoints ----

    @app.get("/health", tags=["ops"])
    async def health() -> dict:
        check = default_health_check()
        result = await check.run()
        return {"status": result.status, "components": result.components}

    @app.get("/metrics", tags=["ops"])
    async def metrics() -> tuple[bytes, str]:
        body, content_type = render_metrics()
        return body, content_type

    @app.get("/", tags=["ops"])
    async def root() -> dict:
        return {
            "name": "craftink-api",
            "version": app.version,
            "docs": app.docs_url,
            "celery_queues": list(celery_app.conf.task_queues_dispatch.keys()),
        }

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):  # noqa: ARG001
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        response = JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_SERVER_ERROR",
                    "message": "internal server error",
                }
            },
        )
        # ServerErrorMiddleware (Starlette, outermost layer) invokes this
        # handler and sends the response from OUTSIDE every user middleware —
        # so AsgiCors never sees it. Attach CORS headers here so a 500 still
        # carries them; otherwise the browser reports the backend failure as a
        # misleading "No CORS header" error instead of the real 500 body.
        origin = request.headers.get("origin")
        if (
            origin
            and origin in settings.cors_origins_list
            and "access-control-allow-origin" not in response.headers
        ):
            response.headers["access-control-allow-origin"] = origin
            response.headers["access-control-allow-credentials"] = "true"
            response.headers["vary"] = "Origin"
        return response

    return app


app = create_app()
