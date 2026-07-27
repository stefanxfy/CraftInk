"""In-process prompt cache — loads every ``prompt.*`` row from
``system_config`` once at startup, then serves every consumer from a
plain dict.

Module-level singleton ``cache`` is mounted on ``app.state.prompt_cache``
by ``app/main.py``'s lifespan hook and by Celery's
``worker_process_init`` signal — see
``apps/api/app/infrastructure/celery/app.py``.

Contract:

  - :meth:`load` issues one SELECT, fills the dict. Idempotent — re-load
    rebuilds from the DB (overwriting in-memory values). Legacy rows
    that still carry a ``placeholders`` key (from the removed template
    machinery) are tolerated — only ``text`` is read.
  - :meth:`get` is the hot-path lookup. Cache hit → admin's saved value.
    Cache miss → ``registry.restore_default(key)`` + ``logger.warning``
    (deduped per key — see ``_MISSED``). This guarantees the pipeline
    NEVER crashes if the cache is empty (e.g. first boot, failed DB
    load, rolled-back migration).
  - :meth:`set_text` mutates the in-memory dict only — the DB write is
    the handler's responsibility (write-through). The next ``get`` in
    the SAME process picks up the new value.
  - :func:`schema_description` is a thin wrapper so callers can pass a
    key to ``pydantic.Field(description=...)`` and have it resolved
    lazily (pydantic evaluates the default eagerly; this indirection
    defers the lookup to ``bind_tools`` time which is per-call).

The cache is intentionally process-local — there is NO pub/sub for
cross-worker reloads. Instead ``run_reflection_graph`` reloads from the
DB at the top of every task (per-task reload), so an admin edit lands
on the NEXT generation task without a worker restart. See
``docs/release-checklist.md`` §10.2.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.models import SystemConfig
from app.infrastructure.prompts.registry import restore_default

logger = logging.getLogger(__name__)


class PromptCache:
    """Process-local cache for admin-editable prompts.

    The same instance is shared across the FastAPI process and the
    Celery worker process (each process loads its own copy at startup —
    one process, one cache).
    """

    def __init__(self) -> None:
        # key → {"text": str, "updated_at": str | None}
        self._entries: dict[str, dict[str, Any]] = {}
        self._loaded_at: Optional[datetime] = None
        # Set of keys for which we've already logged a miss — prevent
        # log spam on every call when a key is genuinely absent.
        self._missed: set[str] = set()

    # ----- load / lifecycle -----

    async def load(self, *, session: AsyncSession) -> int:
        """Read every ``prompt.*`` row from ``system_config``.

        Returns the count of rows loaded (0 if the table is empty).
        Re-running ``load`` rebuilds the in-memory dict from scratch —
        handy for the Celery worker_process_init signal so any stale
        data from a forked child is dropped.

        Only ``text`` is read from each row's ``value_json``; a legacy
        ``placeholders`` key (from the removed template machinery) is
        silently ignored, so old rows need no migration.
        """
        rows = (
            await session.execute(
                select(SystemConfig).where(SystemConfig.key.like("prompt.%"))
            )
        ).scalars().all()

        new_entries: dict[str, dict[str, Any]] = {}
        for row in rows:
            vj = row.value_json or {}
            text = vj.get("text")
            if not isinstance(text, str) or not text:
                # Skip malformed rows — they're never the source of
                # truth (the registry defaults are). Surface a warning
                # so ops can clean up.
                logger.warning(
                    "prompt cache: skipping row with non-string/empty text: key=%s",
                    row.key,
                )
                continue
            new_entries[row.key] = {
                "text": text,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }

        self._entries = new_entries
        self._loaded_at = datetime.now(timezone.utc)
        # Clear miss tracker — keys that were absent in a previous
        # load might now be present after re-load.
        self._missed.clear()
        logger.info("prompt cache loaded: %d entries", len(new_entries))
        return len(new_entries)

    # ----- read path -----

    def get(self, key: str) -> str:
        """Return the live text for ``key`` (cache hit) or the registry
        default (cache miss). Never raises.
        """
        entry = self._entries.get(key)
        if entry is not None:
            return entry["text"]
        if key not in self._missed:
            self._missed.add(key)
            logger.warning(
                "prompt cache miss for key=%s — falling back to registry default",
                key,
            )
        # restore_default raises if the key is unknown — that's a real
        # bug (caller asked for a key the registry doesn't know), so
        # we DO want to surface it.
        return restore_default(key)

    def updated_at_for(self, key: str) -> Optional[str]:
        entry = self._entries.get(key)
        if entry is None:
            return None
        return entry["updated_at"]

    # ----- write path -----

    def set_text(self, key: str, text: str) -> None:
        """Update the in-memory cache after the route layer persisted a
        new value to ``system_config``. The DB write itself is the
        handler's responsibility; this is the in-process half of the
        write-through.
        """
        entry = self._entries.get(key)
        if entry is None:
            # First-ever edit for this key — initialize the bucket.
            entry = {"text": text, "updated_at": None}
            self._entries[key] = entry
        else:
            entry["text"] = text
        # We don't update ``updated_at`` here — the DB row is the
        # source of truth, and the next reload will refresh it.

    # ----- introspection (used by tests) -----

    @property
    def size(self) -> int:
        return len(self._entries)


# Module-level singleton — see the module docstring for who mounts it
# where. Callers import this directly:
#
#     from app.infrastructure.prompts.cache import cache, schema_description
#
# Patching the singleton in tests is supported via
# ``monkeypatch.setattr(cache, "_entries", {...})`` — see
# ``tests/unit/test_prompt_cache.py``.
cache = PromptCache()


def schema_description(key: str) -> str:
    """Resolver for ``pydantic.Field(description=...)`` defaults.

    Pydantic evaluates the default eagerly at class-creation time. If
    we passed a literal string, the description would be frozen at
    import time. Instead we wrap the cache call in a function — when
    pydantic later serialises the schema, ``str(FieldInfo.description)``
    re-runs this function and picks up the live cache value.

    Falls back to the registry default on cache miss (no LLM call is
    the cold-cache path; the lifespan hook loads cache before any
    request lands, so this fallback is only hit in tests).
    """
    return cache.get(key)


__all__ = ["PromptCache", "cache", "schema_description"]
