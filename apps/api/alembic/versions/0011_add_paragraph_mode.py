"""add paragraph_mode to article_tasks

Revision ID: 0011_add_paragraph_mode
Revises: 0010_drop_style_versions
Create Date: 2026-07-26 00:00:00

Adds a per-task ``paragraph_mode`` flag (default OFF) so users can opt into
ReAct-style paragraph-by-paragraph generation in the draft/rewrite nodes:
each paragraph is produced by a separate LLM call and streamed to the client
over WS, then concatenated into one ArticleVersion for reflect review.
``paragraph_mode=False`` keeps the original "emit the whole article in one
structured tool-call" behaviour.

Why default OFF: the one-shot path is the proven baseline; paragraph mode is
a UX/resilience opt-in (live per-paragraph streaming + per-paragraph retry
blast radius), not a correctness requirement. Admins/developers flip it per
task at create / rework time.

Purely additive: existing rows get ``paragraph_mode = false`` via the
``server_default``.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0011_add_paragraph_mode"
down_revision: Union[str, None] = "0010_drop_style_versions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "article_tasks",
        sa.Column(
            "paragraph_mode",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("article_tasks", "paragraph_mode")
