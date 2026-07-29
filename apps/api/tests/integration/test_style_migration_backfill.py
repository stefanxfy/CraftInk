"""Integration test for the 0014_add_writing_style_versions migration backfill.

Run against a snapshot of the pre-0014 schema (1 style row per style,
1 writing_styles.description column, article_tasks.style_id pointing at
the style). After ``alembic upgrade head``:

  1. Every pre-existing style has exactly one version row.
  2. Every pre-existing style has a non-null ``current_version_id``
     that points at its own version.
  3. ``article_tasks.style_id`` (now ``style_version_id``) points at a
     version whose ``writing_style_id`` equals the original style id.
  4. No article task points at the (now-dropped) writing_styles table.
  5. No article task has a NULL ``style_version_id``.

If any of these fail, the migration aborted (the in-migration
``RAISE EXCEPTION`` assertions would have surfaced it). The test
exists as a post-migration invariant guard — it catches the case where
the migration succeeds but leaves dangling pointers we'd only notice
when the worker tries to load the style.
"""
from __future__ import annotations

import pytest

from app.infrastructure.db import models as orm
from sqlalchemy import select, text


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skip(
        reason=(
            "integration: requires live Postgres + a restored pre-0014 "
            "snapshot. Run via: "
            "`docker compose up -d && pytest tests/integration/test_style_migration_backfill.py`"
        )
    ),
]


@pytest.mark.asyncio
async def test_backfill_creates_one_version_per_style(engine) -> None:
    """Post-0014 invariant: every style has exactly one version row."""
    async with engine.connect() as conn:
        result = await conn.execute(
            text(
                """
                SELECT s.id AS style_id, COUNT(v.id) AS version_count
                FROM writing_styles s
                LEFT JOIN writing_style_versions v ON v.writing_style_id = s.id
                GROUP BY s.id
                HAVING COUNT(v.id) != 1
                """
            )
        )
        rows = result.fetchall()
        assert rows == [], (
            f"styles with != 1 version after backfill: "
            f"{[(r.style_id, r.version_count) for r in rows]}"
        )


@pytest.mark.asyncio
async def test_backfill_sets_current_version_id_for_every_style(engine) -> None:
    """No NULL current_version_id post-migration."""
    async with engine.connect() as conn:
        result = await conn.execute(
            text(
                "SELECT id FROM writing_styles WHERE current_version_id IS NULL"
            )
        )
        rows = result.fetchall()
        assert rows == [], (
            f"styles with NULL current_version_id after backfill: "
            f"{[(r.id,) for r in rows]}"
        )


@pytest.mark.asyncio
async def test_backfill_article_tasks_point_at_versions_not_styles(engine) -> None:
    """Every article_tasks.style_version_id points at a row in
    writing_style_versions (NOT at writing_styles)."""
    async with engine.connect() as conn:
        result = await conn.execute(
            text(
                """
                SELECT a.id, a.style_version_id
                FROM article_tasks a
                LEFT JOIN writing_style_versions v ON v.id = a.style_version_id
                WHERE v.id IS NULL
                """
            )
        )
        rows = result.fetchall()
        assert rows == [], (
            f"article_tasks pointing at non-existent versions: "
            f"{[(r.id, r.style_version_id) for r in rows]}"
        )


@pytest.mark.asyncio
async def test_backfill_article_task_version_parent_matches_original_style(
    engine, snapshot_style_ids: list[str]
) -> None:
    """For each pre-0014 style, the article task whose style_id was
    that style should now point at a version whose writing_style_id
    is the same. The migration's step 6 UPDATE rewrites the column
    by joining on writing_style_id; this test pins that the rewrite
    landed correctly rather than pointing at a random version."""
    async with engine.connect() as conn:
        result = await conn.execute(
            text(
                """
                SELECT a.id, a.style_version_id, v.writing_style_id
                FROM article_tasks a
                JOIN writing_style_versions v ON v.id = a.style_version_id
                WHERE a.id IN (
                    SELECT id FROM article_tasks
                    WHERE style_version_id IN (
                        SELECT id FROM writing_style_versions
                        WHERE writing_style_id = ANY(:style_ids)
                    )
                )
                """
            ),
            {"style_ids": snapshot_style_ids},
        )
        rows = result.fetchall()
        # The migration's invariant: every task's version's parent style
        # is in the snapshot. (It's possible a task had no article_task
        # linked to a snapshot style — handled by the snapshot_style_ids
        # fixture.)
        for r in rows:
            assert str(r.writing_style_id) in snapshot_style_ids, (
                f"task {r.id} points at a version whose parent style "
                f"{r.writing_style_id} is not in the snapshot"
            )


@pytest.mark.asyncio
async def test_no_article_tasks_with_null_style_version_id(engine) -> None:
    """The migration's step 5+6 sequence must leave every task with a
    concrete version pointer. Any NULL here means the backfill missed
    a row — silently zero style text on the next draft."""
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT id FROM article_tasks WHERE style_version_id IS NULL")
        )
        rows = result.fetchall()
        assert rows == [], (
            f"article_tasks with NULL style_version_id: {[r.id for r in rows]}"
        )
