"""Prometheus metrics (T021)."""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from typing import Callable

from fastapi import Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger(__name__)


REGISTRY = CollectorRegistry()
HTTP_REQUESTS = Counter(
    "craftink_http_requests_total",
    "Count of HTTP requests",
    labelnames=("method", "path", "status"),
    registry=REGISTRY,
)
HTTP_LATENCY = Histogram(
    "craftink_http_request_duration_ms",
    "Latency of HTTP requests in milliseconds",
    labelnames=("method", "path"),
    buckets=(5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000),
    registry=REGISTRY,
)
CELERY_TASK_OUTCOMES = Counter(
    "craftink_celery_task_outcomes_total",
    "Celery task outcomes by name",
    labelnames=("task", "outcome"),
    registry=REGISTRY,
)
USAGE_TOKENS = Counter(
    "craftink_llm_tokens_total",
    "Token totals attributed to LLM calls",
    labelnames=("provider", "model", "kind"),
    registry=REGISTRY,
)


def increment(metric: Counter, **labels: str | int) -> None:
    metric.labels(**{k: str(v) for k, v in labels.items()}).inc()


def histogram(obs: Histogram, value: float, **labels: str | int) -> None:
    obs.labels(**{k: str(v) for k, v in labels.items()}).observe(value)


@contextmanager
def latency_ms(metric: Histogram, **labels: str | int):
    start = time.perf_counter()
    try:
        yield
    finally:
        elapsed = (time.perf_counter() - start) * 1000
        histogram(metric, elapsed, **labels)


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable):
        start = time.perf_counter()
        try:
            response: Response = await call_next(request)
            elapsed_ms = (time.perf_counter() - start) * 1000
            template = request.scope.get("route").path if request.scope.get("route") else request.url.path
            increment(
                HTTP_REQUESTS,
                method=request.method,
                path=template,
                status=str(response.status_code),
            )
            histogram(
                HTTP_LATENCY,
                elapsed_ms,
                method=request.method,
                path=template,
            )
            return response
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000
            increment(
                HTTP_REQUESTS,
                method=request.method,
                path=request.url.path,
                status="500",
            )
            logger.exception("request handling failed: %s", exc)
            raise


def install_fastapi_middleware(app) -> None:
    app.add_middleware(MetricsMiddleware)


def render_metrics() -> tuple[bytes, str]:
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
