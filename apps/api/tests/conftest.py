"""Shared pytest fixtures for CraftInk.

Adds an in-memory sqlite test database override for any handler-level tests that
need an AsyncSession, plus a deterministic KEK for API-key cipher tests.
"""
from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

import pytest

# Make the api package importable from any cwd.
# parents[0]=tests/, parents[1]=apps/api/ — that's where the `app` package lives.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Sane defaults for unit tests (so settings.py doesn't blow up on import).
os.environ.setdefault(
    "API_KEY_ENCRYPTION_KEK",
    base64.b64encode(b"0" * 32).decode("ascii"),  # 32 bytes of ASCII zeros
)
os.environ.setdefault("JWT_SECRET", "test-secret-do-not-use-in-prod")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./var/test.db")
# Unit tests never hit a real LLM. Force the deterministic stand-in so any
# code path that resolves a provider stays offline. Integration tests set
# this explicitly too (they override DATABASE_URL); this default covers the
# pure-unit case.
os.environ.setdefault("LLM_MODE", "deterministic")
# Unit tests never start the Redis event bridge / never publish through Redis
# — the default ``publish_task_event`` fan-out falls back to the in-process
# bus so tests stay hermetic and don't need a live Redis. Integration tests
# that exercise the bridge set this back to "true" per-test.
os.environ.setdefault("EVENTS_REDIS_ENABLED", "false")


@pytest.fixture
def fixed_kek_bytes() -> bytes:
    return b"k" * 32


@pytest.fixture
def fixed_kek_b64(fixed_kek_bytes) -> str:
    return base64.b64encode(fixed_kek_bytes).decode("ascii")


@pytest.fixture(autouse=True)
def isolate_env(monkeypatch):
    """Avoid cross-test bleed on env reads."""
    monkeypatch.setenv("APP_ENV", "test")
    yield
