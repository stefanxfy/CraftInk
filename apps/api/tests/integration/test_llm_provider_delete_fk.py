"""Regression: deleting an LLM provider must null-out referencing tasks, not crash.

Reproduces the FK violation seen in the field:

    sqlalchemy.exc.IntegrityError: update or delete on table
    "llm_provider_configs" violates foreign key constraint
    "article_tasks_llm_provider_config_id_fkey" on table "article_tasks"

The fix is migration 0005_llm_provider_set_null: column becomes nullable and
the FK uses ``ON DELETE SET NULL``. The runtime in
``app/infrastructure/langgraph/draft_only.py`` already falls back to the
deterministic stand-in when the FK is NULL or the config row is missing, so
post-delete tasks keep working — we don't need to assert that here, only the
delete-and-survive contract.

Two layers of assertion:

1. **Schema shape** — the FK on ``article_tasks.llm_provider_config_id`` is
   declared with ``ON DELETE SET NULL`` and the column is nullable. This is
   the actual contract the migration wrote.
2. **HTTP round-trip** — ``DELETE /v1/llm-providers/{id}`` against a provider
   that has a referencing task returns 204, and the surviving task's FK is
   now NULL (verified by re-fetching the task).
"""
from __future__ import annotations

import uuid

import pytest

from tests.integration.conftest import create_task


@pytest.mark.asyncio
async def test_article_tasks_fk_is_set_null(app_client):
    """The schema contract: referencing tasks should be NULLed, not blocked."""
    _, _, engine = app_client

    # Inspect pg_constraint for the actual FK definition. The pg catalog's
    # ``confdeltype`` enum maps ON DELETE action as:
    #   'a' = NO ACTION (default), 'r' = RESTRICT, 'c' = CASCADE,
    #   'n' = SET NULL,    'd' = SET DEFAULT.
    # We want 'n'.
    from sqlalchemy import text

    async with engine.connect() as conn:
        result = await conn.execute(
            text(
                """
                SELECT c.confdeltype,
                       (SELECT is_nullable
                          FROM information_schema.columns
                         WHERE table_name = 'article_tasks'
                           AND column_name = 'llm_provider_config_id') AS is_nullable
                  FROM pg_constraint c
                  JOIN pg_class t ON t.oid = c.conrelid
                 WHERE t.relname = 'article_tasks'
                   AND c.conname = 'article_tasks_llm_provider_config_id_fkey'
                """
            )
        )
        row = result.first()

    assert row is not None, (
        "FK article_tasks_llm_provider_config_id_fkey not found — "
        "migration 0005_llm_provider_set_null not applied to craftink_test."
    )
    # asyncpg returns pg_constraint.confdeltype as ``bytes`` (b'n' for
    # SET NULL). Compare against the bytes literal — converting to str
    # here would mask codec errors on weird driver versions.
    confdeltype, is_nullable = row[0], row[1]
    assert confdeltype == b"n", (
        f"expected ON DELETE SET NULL (b'n'), got {confdeltype!r}. "
        "Re-apply migration 0005_llm_provider_set_null to craftink_test."
    )
    assert is_nullable == "YES", (
        f"expected column to be nullable, got is_nullable={is_nullable!r}"
    )


@pytest.mark.asyncio
async def test_delete_provider_nulls_referencing_task(app_client, seeded_prereqs):
    """End-to-end: create a task, delete its provider, task survives with FK=NULL.

    Note: ``GET /v1/tasks/{id}`` does NOT serialize ``llm_provider_config_id``
    in its response shape (verified against
    ``app/adapters/http/routes/tasks.py:get_task``), so we read the FK column
    directly through the test engine — the assertion target is the SCHEMA
    behaviour, not the HTTP serialization of the task detail payload.
    """
    app, client, engine = app_client

    task_id, _ = await create_task(client, seeded_prereqs, topic="FK-delete regression")

    from sqlalchemy import text

    async with engine.connect() as conn:
        pre = await conn.execute(
            text("SELECT llm_provider_config_id FROM article_tasks WHERE id = :id"),
            {"id": task_id},
        )
        pre_value = pre.scalar()
    assert str(pre_value) == seeded_prereqs["llm_provider_config_id"], (
        f"pre-delete FK should match seeded provider, got {pre_value!r}"
    )

    # Delete the provider. Pre-fix this raises asyncpg.ForeignKeyViolationError
    # which surfaces as 500 IntegrityError. Post-fix the row is deleted and
    # referencing tasks get FK=NULL via ON DELETE SET NULL.
    delete_resp = await client.delete(
        f"/v1/llm-providers/{seeded_prereqs['llm_provider_config_id']}"
    )
    assert delete_resp.status_code == 204, (
        f"DELETE should return 204, got {delete_resp.status_code} body={delete_resp.text!r}"
    )

    # Task still exists, FK is now NULL.
    async with engine.connect() as conn:
        post = await conn.execute(
            text("SELECT id, llm_provider_config_id FROM article_tasks WHERE id = :id"),
            {"id": task_id},
        )
        row = post.first()
    assert row is not None, "task should NOT have been cascade-deleted by SET NULL"
    assert row[1] is None, (
        f"expected FK nulled-out, got {row[1]!r}. ON DELETE SET NULL not effective."
    )

    # And the provider is gone.
    get_resp = await client.get(
        f"/v1/llm-providers/{seeded_prereqs['llm_provider_config_id']}"
    )
    assert get_resp.status_code == 404


@pytest.mark.asyncio
async def test_delete_provider_with_no_references(app_client, seeded_prereqs):
    """Plain delete path (no referencing tasks) must still work unchanged."""
    app, client, engine = app_client

    # Use the seeded provider directly — create_task left a reference on it,
    # so spin up a second provider that has no tasks. Sanity test for the
    # happy path without contention.
    from app.infrastructure.db.models import LlmProviderConfigORM
    from app.infrastructure.db.session import get_session

    new_id = uuid.uuid4()
    async with engine.connect() as conn:
        await conn.execute(
            LlmProviderConfigORM.__table__.insert().values(
                id=new_id,
                display_name="orphan",
                base_url="http://orphan/v1",
                api_key_ciphertext="stub",
                model_name="stub-model",
            )
        )
        await conn.commit()

    resp = await client.delete(f"/v1/llm-providers/{new_id}")
    assert resp.status_code == 204
