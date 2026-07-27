"""make article_tasks.llm_provider_config_id nullable with ON DELETE SET NULL

Revision ID: 0005_llm_provider_set_null
Revises: 0003_add_celery_task_id
Create Date: 2026-07-20 00:00:00

Mirror of ``alembic/versions/0005_llm_provider_set_null.py`` for the
legacy Docker-init migration tree under ``migrations/versions/``. Both
trees must receive this revision: the canonical Alembic tree is driven
by ``alembic upgrade head`` for live DBs, while this legacy tree is
consumed by the docker-compose initialiser when bootstrapping a fresh
PostgreSQL container.

Subtree chain is independent — the canonical tree tops out at
``0004_align_embedding_dim_256``; this one tops out at
``0003_add_celery_task_id``. The migration BODY must stay identical
across trees; only ``down_revision`` differs.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op


revision: str = "0005_llm_provider_set_null"
down_revision: Union[str, None] = "0003_add_celery_task_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE article_tasks "
        "ALTER COLUMN llm_provider_config_id DROP NOT NULL"
    )
    op.execute(
        "ALTER TABLE article_tasks "
        "DROP CONSTRAINT IF EXISTS article_tasks_llm_provider_config_id_fkey"
    )
    op.execute(
        "ALTER TABLE article_tasks "
        "ADD CONSTRAINT article_tasks_llm_provider_config_id_fkey "
        "FOREIGN KEY (llm_provider_config_id) "
        "REFERENCES llm_provider_configs(id) ON DELETE SET NULL"
    )


def downgrade() -> None:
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
