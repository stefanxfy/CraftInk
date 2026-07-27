"""E2E smoke: a real HTTP round-trip through the task pipeline.

Run via:
    $ docker compose -f infra/docker-compose.yml up -d postgres redis
    $ pytest -m e2e tests/e2e

When run in CI a service container runs Postgres + Redis. Locally you can skip
the e2e suite with `pytest -m "not e2e"` while iterating on unit tests.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


pytestmark = pytest.mark.e2e


@pytest.mark.asyncio
async def test_e2e_task_lifecycle_mocked():
    """Stub: full lifecycle is exercised via Playwright at apps/web/tests/e2e in Phase 10.

    We intentionally leave this as a marked-skip until docker-compose is wired
    into CI. The contract is documented in `docs/e2e-scenarios.md`.
    """
    pytest.skip("e2e suite runs against Playwright + docker-compose in Phase 10")
