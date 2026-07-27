"""Service health probes."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field
from typing import Awaitable, Callable

from sqlalchemy import text

from app.core.settings import get_settings
from app.infrastructure.db.session import async_session_factory
from app.infrastructure.redis.client import get_redis
from app.infrastructure.storage.client import get_storage

logger = logging.getLogger(__name__)


HealthProbe = Callable[[], Awaitable[bool]]


@dataclass
class Health:
    status: str = "ok"
    components: dict[str, dict] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class HealthCheck:
    """Composite health check with deterministic probe order."""

    probes: list[tuple[str, HealthProbe]]

    async def run(self) -> Health:
        results: dict[str, dict] = {}
        unhealthy: list[str] = []
        for name, probe in self.probes:
            ok = False
            err: str | None = None
            try:
                ok = await probe()
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
                logger.warning("health probe %s raised: %s", name, err)
            entry = {"healthy": bool(ok)}
            if err:
                entry["error"] = err
            results[name] = entry
            if not ok:
                unhealthy.append(name)
        return Health(status="degraded" if unhealthy else "ok", components=results)


async def ping_db() -> bool:
    factory = async_session_factory()
    try:
        async with factory() as session:
            result = await session.execute(text("SELECT 1"))
            return result.scalar() == 1
    except Exception as exc:  # noqa: BLE001
        logger.warning("db ping failed: %s", exc)
        return False


async def ping_redis() -> bool:
    try:
        return bool(await get_redis().ping())
    except Exception as exc:  # noqa: BLE001
        logger.warning("redis ping failed: %s", exc)
        return False


async def ping_object_storage() -> bool:
    try:
        # Bucket HEAD is the cheapest existence probe
        get_storage().ensure_bucket()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("storage ping failed: %s", exc)
        return False


def default_health_check() -> HealthCheck:
    return HealthCheck(
        [
            ("database", ping_db),
            ("redis", ping_redis),
            ("storage", ping_object_storage),
        ]
    )
