"""make article_tasks.llm_provider_config_id nullable with ON DELETE SET NULL

Revision ID: 0005_llm_provider_set_null
Revises: 0004_align_embedding_dim_256
Create Date: 2026-07-20 00:00:00

Resolves a FK blocker on ``DELETE /v1/llm-providers/{id}``: the original
schema declared ``article_tasks.llm_provider_config_id`` as
``NOT NULL`` with no ``ON DELETE`` clause, so deleting a provider that
still had referencing tasks raised
``asyncpg.exceptions.ForeignKeyViolationError``.

The runtime code in ``app/infrastructure/langgraph/draft_only.py``
already implements the policy that a task whose provider config is
missing or NULL falls back to ``DeterministicLlmProvider`` (see the
``Resolution order`` docstring). This migration aligns the schema with
that runtime contract: we make the column nullable and add ``ON DELETE
SET NULL`` so deleting a provider nullifies the FK on referencing tasks
instead of violating it.

The migration is idempotent against the legacy state where the
constraint was created without ``ondelete`` and the column was
``NOT NULL``. We drop with ``IF EXISTS`` to keep the upgrade safe
on databases whose constraint name may have drifted across prior
backports.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op


revision: str = "0005_llm_provider_set_null"
down_revision: Union[str, None] = "0004_align_embedding_dim_256"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Loosen nullability BEFORE dropping/recreating the FK constraint.
    #    The original column was NOT NULL — without this, existing rows
    #    would block the column type change.
    op.execute(
        "ALTER TABLE article_tasks "
        "ALTER COLUMN llm_provider_config_id DROP NOT NULL"
    )
    # 2. Drop the legacy FK constraint if present (defensive against
    #    backported schemas where the constraint name may differ).
    op.execute(
        "ALTER TABLE article_tasks "
        "DROP CONSTRAINT IF EXISTS article_tasks_llm_provider_config_id_fkey"
    )
    # 3. Re-add with ON DELETE SET NULL so deleting a provider
    #    nullifies the FK on referencing tasks rather than failing.
    op.execute(
        "ALTER TABLE article_tasks "
        "ADD CONSTRAINT article_tasks_llm_provider_config_id_fkey "
        "FOREIGN KEY (llm_provider_config_id) "
        "REFERENCES llm_provider_configs(id) ON DELETE SET NULL"
    )


def downgrade() -> None:
    # Reverse: drop SET NULL FK, re-add plain FK, then enforce NOT NULL.
    # NOTE: any rows whose FK is currently NULL will BREAK this downgrade.
    # The downgrade is therefore data-destructive on databases with
    # already-nulled FKs (i.e. any DB that was touched by upgrade()).
    op.execute(
        "ALTER TABLE article_tasks "
        "DROP CONSTRAINT IF EXISTS article_tasks_llm_provider_config_id_fkey"
    )
    op.execute(
        "ALTER TABLE article_tasks "
        "ADD CONSTRAINT article_tasks_llm_provider_config_id_fkey "
        "FOREIGN KEY (llm_provider_config_id) "
        "REFERENCES llm_provider_configs(id)"
    )
    op.execute(
        "ALTER TABLE article_tasks "
        "ALTER COLUMN llm_provider_config_id SET NOT NULL"
    )
