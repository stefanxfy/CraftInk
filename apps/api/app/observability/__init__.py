"""Observability package — Prometheus metrics + tracing shims."""
from .health import Health, HealthCheck, ping_db, ping_object_storage, ping_redis
from .llm_call_logger import LlmCallLogger, install_llm_call_logger, serialize
from .llm_http_logger import (
    get_instrumented_async_client,
    http_trace_id_scope,
    install_llm_http_logger,
    reset_singleton as reset_llm_http_singleton,
)
from .metrics import REGISTRY, histogram, increment, install_fastapi_middleware

__all__ = [
    "Health",
    "HealthCheck",
    "LlmCallLogger",
    "REGISTRY",
    "get_instrumented_async_client",
    "histogram",
    "http_trace_id_scope",
    "increment",
    "install_fastapi_middleware",
    "install_llm_call_logger",
    "install_llm_http_logger",
    "ping_db",
    "ping_object_storage",
    "ping_redis",
    "reset_llm_http_singleton",
    "serialize",
]
