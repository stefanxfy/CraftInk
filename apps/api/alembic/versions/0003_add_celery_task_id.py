"""Add celery_task_id column to task_runs (US4 / T094).

Revision ID: 0003_add_celery_task_id
Revises: 0002_init_schema
Create Date: 2026-07-19 12:00:00

The column stores the Celery request.id for the in-flight worker task driving
this run. CancelTaskHandler reads it to call ``control.revoke`` on cancellation
(FR-021). Nullable: existing runs (or runs whose worker has finished) have
no celery task id.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0003_add_celery_task_id"
down_revision: Union[str, None] = "0002_init_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = {col["name"] for col in inspector.get_columns("task_runs")}
    if "celery_task_id" not in existing:
        op.add_column(
            "task_runs",
            sa.Column("celery_task_id", sa.String(length=64), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = {col["name"] for col in inspector.get_columns("task_runs")}
    if "celery_task_id" in existing:
        op.drop_column("task_runs", "celery_task_id")
