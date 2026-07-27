"""0003_add_materials_payload_cache

Adds the missing ``payload_cache`` JSONB column to ``materials`` to
bring the migration in line with ``MaterialORM`` (which has had this
field since US3 — see data-model §2.7). Pre-existing Phase 6
integration tests never exercised the material → chunk FK insert path
so the drift went undetected; Step 7's ``test_citation_detail_routes``
is the first to seed a chunk via real PG.

This migration is non-destructive (``nullable=True``, ``server_default
NULL``) so re-running it on the production ``craftink`` DB is safe.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0003_add_materials_payload_cache"
# Originally (mis)branched from 0004_align_embedding_dim_256, which created a
# second alembic head alongside the main line and blocked ``alembic upgrade
# head``. Re-pointed to 0008_needs_optimization so the chain is single-head
# and linear: ... → 0008 → this → 0009_task_run_stages (head). The revision
# id is left as-is (only the parent pointer was wrong — the change itself
# is still the needed ``materials.payload_cache`` column that 0002 never
# created).
down_revision = "0008_needs_optimization"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "materials",
        sa.Column(
            "payload_cache",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("materials", "payload_cache")
