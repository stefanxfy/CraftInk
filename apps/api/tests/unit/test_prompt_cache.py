"""Unit tests for ``app.infrastructure.prompts.cache.PromptCache``.

Behaviour to pin:

  - :meth:`load` populates ``_entries`` from ``system_config`` rows
    whose key starts with ``prompt.``.
  - :meth:`get` returns the cached value when present, otherwise falls
    back to the registry default + a one-shot warning.
  - :meth:`set_text` mutates the in-memory dict so the next
    ``get`` in the same process picks up the new value.
  - ``schema_description(key)`` is a thin wrapper around ``cache.get``
    used in pydantic ``Field(description=...)`` defaults.

All tests use an in-memory ``AsyncMock`` session — no DB round-trip.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.infrastructure.prompts.cache import (
    PromptCache,
    cache,
    schema_description,
)


@pytest.fixture
def fresh_cache() -> PromptCache:
    """A brand-new cache with no entries — every test starts empty."""
    return PromptCache()


def _row(key: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        key=key,
        value_json={"text": text},
        description="desc",
        updated_at=datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------
# load()
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_load_populates_entries_from_db(fresh_cache: PromptCache) -> None:
    rows = [
        _row("prompt.extract_style.system", "hello"),
        _row("prompt.actor.format.rubric", "rubric text"),
    ]
    session = AsyncMock()
    # session.execute(...).scalars().all() returns the rows
    scalars_result = SimpleNamespace(all=lambda: rows)
    execute_result = SimpleNamespace(scalars=lambda: scalars_result)
    session.execute = AsyncMock(return_value=execute_result)

    count = await fresh_cache.load(session=session)
    assert count == 2
    assert fresh_cache.size == 2
    assert fresh_cache.get("prompt.extract_style.system") == "hello"


@pytest.mark.asyncio
async def test_load_skips_empty_text_rows(fresh_cache: PromptCache) -> None:
    """A row with empty/non-string ``text`` is dropped — the registry
    default is the source of truth, never a half-loaded row."""
    rows = [
        _row("prompt.extract_style.system", "valid"),
        _row("prompt.actor.role_line.drafter", ""),  # empty — skip
    ]
    scalars_result = SimpleNamespace(all=lambda: rows)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=SimpleNamespace(scalars=lambda: scalars_result))

    count = await fresh_cache.load(session=session)
    assert count == 1
    assert "prompt.extract_style.system" in fresh_cache._entries
    assert "prompt.actor.role_line.drafter" not in fresh_cache._entries


@pytest.mark.asyncio
async def test_load_clears_miss_tracker_for_reload(fresh_cache: PromptCache) -> None:
    """After a miss → fallback, a subsequent load that includes the
    key must NOT keep emitting the miss warning."""
    # First: miss warning.
    _ = fresh_cache.get("prompt.extract_style.system")
    assert "prompt.extract_style.system" in fresh_cache._missed

    # Then load with the row present.
    rows = [_row("prompt.extract_style.system", "real text")]
    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))
    )
    await fresh_cache.load(session=session)
    assert fresh_cache._missed == set()


@pytest.mark.asyncio
async def test_reload_picks_up_db_edits_made_after_initial_load(
    fresh_cache: PromptCache,
) -> None:
    """Per-task reload contract: a DB edit made AFTER the initial load
    (e.g. an admin edit that landed via the FastAPI process while the
    worker was already running) must be visible after the next ``load``.

    This is the unit-level guarantee behind ``run_reflection_graph``'s
    per-task reload — without it the worker's in-process snapshot stays
    stale until a restart (the "edited prompt never took effect" bug).
    """
    rows_v1 = [_row("prompt.actor.role_line.drafter", "v1-boot-snapshot")]
    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows_v1))
    )
    await fresh_cache.load(session=session)
    assert fresh_cache.get("prompt.actor.role_line.drafter") == "v1-boot-snapshot"

    # Admin edits via the FastAPI process → DB now holds v2. The worker's
    # in-memory dict still has v1 until the next reload (no pub/sub).
    rows_v2 = [_row("prompt.actor.role_line.drafter", "v2-admin-edit")]
    session.execute = AsyncMock(
        return_value=SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows_v2))
    )
    await fresh_cache.load(session=session)
    assert fresh_cache.get("prompt.actor.role_line.drafter") == "v2-admin-edit"


# ---------------------------------------------------------------------
# get()
# ---------------------------------------------------------------------


def test_get_returns_cached_value(fresh_cache: PromptCache) -> None:
    fresh_cache.set_text("prompt.extract_style.system", "cached text")
    assert fresh_cache.get("prompt.extract_style.system") == "cached text"


def test_get_falls_back_to_registry_default(fresh_cache: PromptCache) -> None:
    """Cache miss returns the registry default — never raises."""
    text = fresh_cache.get("prompt.extract_style.system")
    assert text  # non-empty
    assert "文风分析师" in text  # verbatim registry default


def test_get_logs_miss_once_per_key(fresh_cache: PromptCache, caplog) -> None:
    caplog.set_level("WARNING")
    _ = fresh_cache.get("prompt.extract_style.system")
    _ = fresh_cache.get("prompt.extract_style.system")
    _ = fresh_cache.get("prompt.extract_style.system")
    miss_records = [r for r in caplog.records if "cache miss" in r.message]
    assert len(miss_records) == 1, (
        "miss warning must dedup per key — got "
        f"{len(miss_records)} records"
    )


def test_get_unknown_key_raises(fresh_cache: PromptCache) -> None:
    """A truly unknown key (not in the registry) bubbles up — caller
    has a bug, don't silently hide it."""
    with pytest.raises(Exception):
        # ValidationError — don't pin the type to avoid overcoupling.
        fresh_cache.get("prompt.does.not.exist")


# ---------------------------------------------------------------------
# set_text()
# ---------------------------------------------------------------------


def test_set_text_creates_entry_when_missing(fresh_cache: PromptCache) -> None:
    fresh_cache.set_text("prompt.extract_style.system", "first edit")
    assert fresh_cache.size == 1
    assert fresh_cache.get("prompt.extract_style.system") == "first edit"


def test_set_text_overwrites_existing_entry(fresh_cache: PromptCache) -> None:
    fresh_cache.set_text("prompt.extract_style.system", "v1")
    fresh_cache.set_text("prompt.extract_style.system", "v2")
    assert fresh_cache.get("prompt.extract_style.system") == "v2"


# ---------------------------------------------------------------------
# module-level singleton + schema_description wrapper
# ---------------------------------------------------------------------


def test_module_singleton_is_prompt_cache_instance() -> None:
    assert isinstance(cache, PromptCache)


def test_schema_description_returns_cached_text() -> None:
    cache.set_text("prompt.schema.markdown_content.description", "DESC")
    try:
        assert schema_description(
            "prompt.schema.markdown_content.description"
        ) == "DESC"
    finally:
        # Don't leak the override into other tests.
        cache._entries.clear()


def test_schema_description_falls_back_on_miss() -> None:
    cache._entries.clear()
    desc = schema_description("prompt.schema.markdown_content.description")
    assert "段落正文" in desc, "must fall back to registry default verbatim"


__all__ = []
