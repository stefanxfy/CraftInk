"""add writing_guidance to article_tasks

Revision ID: 0012_add_writing_guidance
Revises: 0011_add_paragraph_mode
Create Date: 2026-07-27 00:00:00

Adds a per-task ``writing_guidance`` free-text column (nullable). Users can
type an optional short directive (<=200 chars, enforced at the API schema
layer) that gets appended to the system prompt of every generation actor
(draft / reflect / rewrite), paralleling how ``writing_style`` is injected.

Why nullable + no server_default: the field is optional; empty/NULL means
"no extra guidance" and the prompt builder simply omits the section. Unlike
``paragraph_mode`` there is no behaviour change for existing rows — a NULL
column reads back as "" and is a no-op at prompt-build time.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0012_add_writing_guidance"
down_revision: Union[str, None] = "0011_add_paragraph_mode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "article_tasks",
        sa.Column("writing_guidance", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("article_tasks", "writing_guidance")
