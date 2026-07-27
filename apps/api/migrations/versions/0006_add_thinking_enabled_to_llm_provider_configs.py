"""add thinking_enabled to llm_provider_configs

Revision ID: 0006_add_thinking_enabled
Revises: 0005_llm_provider_set_null
Create Date: 2026-07-20 00:00:00

Mirror of ``alembic/versions/0006_add_thinking_enabled_to_llm_provider_configs.py``
for the legacy Docker-init migration tree under ``migrations/versions/``.
The migration BODY must stay identical across trees; only the file
header differs.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006_add_thinking_enabled"
down_revision: Union[str, None] = "0005_llm_provider_set_null"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "llm_provider_configs",
        sa.Column(
            "thinking_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("llm_provider_configs", "thinking_enabled")