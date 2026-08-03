"""Application settings sourced from environment variables.

Reads once per process via LRU-cache; use `get_settings()` everywhere.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """CraftInk API runtime configuration."""

    model_config = SettingsConfigDict(
        env_file=(".env", "app/.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- Runtime ----
    env: Literal["development", "staging", "test", "production"] = "development"
    log_level: str = "INFO"
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # ---- Database ----
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/craftink"
    sync_database_url: str = "postgresql://postgres:postgres@localhost:5432/craftink"
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_pool_max_overflow: int = Field(default=20, ge=0, le=200)
    db_echo: bool = False

    # ---- Redis / Celery ----
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    # Cross-process task-event fan-out via Redis Pub/Sub (the live WebSocket
    # channel). On in prod/dev; off in unit tests so they stay hermetic (the
    # default ``publish_task_event`` fan-out falls back to the in-process bus).
    events_redis_enabled: bool = True

    # ---- Storage ----
    s3_endpoint: str = "http://localhost:9000"
    s3_access_key: str = "craftink"
    s3_secret_key: str = "craftink123"
    s3_bucket: str = "craftink"
    s3_region: str = "us-east-1"
    s3_secure: bool = False
    s3_public_endpoint: str = "http://localhost:9000"  # for url builder

    # ---- Security ----
    api_key_encryption_kek: str = ""  # 32 bytes base64
    jwt_secret: str = "change-me"
    jwt_algorithm: str = "HS256"
    jwt_access_token_ttl_seconds: int = 3600
    ws_token_ttl_seconds: int = 300
    # Comma-separated origins allowed by CORS (env: CORS_ORIGINS). The dev
    # frontend runs on http://localhost:3000. Read by the pure-ASGI CORS
    # middleware so that error responses (500s) still carry CORS headers —
    # Starlette's BaseHTTPMiddleware-based CORSMiddleware drops them on the
    # exception path (encode/starlette#1175), which makes every backend 500
    # surface in the browser as a misleading CORS error.
    cors_origins: str = "http://localhost:3000"
    # Public base URL the *browser* uses to reach this API. Used by renderers
    # (publish preview, future share links) when they embed absolute URLs in
    # HTML — those URLs must resolve against the API origin, not the frontend
    # origin, otherwise the browser will hit the frontend's host and 404
    # (Next dev server has no /v1 rewrite). Env: PUBLIC_API_BASE_URL. Dev
    # default ``http://localhost:8000`` matches the local API port.
    public_api_base_url: str = "http://localhost:8000"

    # ---- Observability (T158) ----
    # When ``sentry_dsn`` is empty, ``init_sentry`` is a no-op so dev /
    # CI runs aren't dragged through the SDK lifecycle.
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = 0.0  # 0.0 = performance off; raise in prod
    sentry_profiles_sample_rate: float = 0.0
    app_version: str = "0.1.0"

    # ---- LLM ----
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    langchain_tracing_v2: bool = False
    llm_default_request_timeout_seconds: int = 60
    llm_default_max_retries: int = 2
    # ``auto`` = resolve the real provider from each task's
    # ``llm_provider_config_id`` (MinMax / GLM via OpenAiCompatibleProvider).
    # ``deterministic`` = force the stand-in DeterministicLlmProvider so the
    # graph runs offline / in tests without hitting a real API. Env: LLM_MODE.
    llm_mode: Literal["auto", "deterministic"] = "auto"

    # ---- Limits ----
    markdown_max_bytes: int = 5 * 1024 * 1024  # 5MB
    zip_max_bytes: int = 200 * 1024 * 1024  # 200MB
    zip_max_file_count: int = 20_000  # raised 2026-07-20: real uploads hit 12503+ files (zip-guard D-09)
    # Web fetch response cap. Default 10 MB covers mp.weixin.qq.com long-form
    # articles (typically 3-6 MB after curl-cffi's full HTML rendering, with
    # inline styles + fonts + base64 images) while keeping ``markdown_max_bytes``
    # (5 MB) comfortably within extraction reach — large HTML usually compresses
    # 2-3x down to readable markdown. Bumped from 2 MB on 2026-07-23 after the
    # WeChat article URL ``iLPc6v6SF3AirbUhI3O6CA`` legitimately hit the cap.
    # Env: WEB_FETCH_MAX_BYTES.
    web_fetch_max_bytes: int = 10 * 1024 * 1024  # 10 MB
    web_fetch_timeout_seconds: int = 10
    # Backend for the material-import web fetcher. ``curl_cffi`` impersonates a
    # real Chrome 120 client (TLS fingerprint + headers + HTTP/2 frame order),
    # which is what mp.weixin.qq.com and other WeChat-style anti-bot gates
    # require to return the actual article HTML instead of a verification
    # shell. ``httpx`` is kept as the fallback when curl-cffi is unavailable
    # in the deployment image. Env: WEB_FETCH_BACKEND.
    web_fetch_backend: Literal["curl_cffi", "httpx"] = "curl_cffi"
    # Browser profile to impersonate when ``web_fetch_backend == "curl_cffi"``.
    # Anything supported by curl-cffi's ``impersonate=`` kwarg works; pinned to
    # a stable Chrome release for reproducibility. Env: WEB_FETCH_IMPERSONATE.
    web_fetch_impersonate: str = "chrome120"
    # If ``curl_cffi`` fails to import, fall back to ``httpx`` rather than
    # hard-failing the worker. Set to ``False`` in production if you want to
    # surface the missing dependency instead of silently degrading. Env:
    # WEB_FETCH_FALLBACK_TO_HTTPX.
    web_fetch_fallback_to_httpx: bool = True
    rate_limit_user_per_min: int = 120
    rate_limit_task_create_per_min: int = 30

    # ---- Reflection defaults (D-10) ----
    reflection_max_rounds_default: int = 5
    reflection_default_rounds: int = 2
    review_pass_threshold: int = 90

    # ---- Web search (multi-provider, failover) ----
    # Per-provider retry count for retriable errors (rate-limit / timeout /
    # network) before the orchestrator fails over to the next enabled provider.
    web_search_max_retries_per_provider: int = 2
    # Hard cap on total search queries honored per execute_tools call, so a
    # model that emits a long retrieval_queries list can't fan out unbounded
    # searches (mirrors react-agent-reflexion's MAX_QUERIES). 0 = no cap.
    web_search_max_queries_per_run: int = 6

    # ---- Paths ----
    storage_root: Path = Path("./var/storage")
    upload_tmp: Path = Path("./var/tmp")

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse CORS_ORIGINS (comma-separated) into a list of origins."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
