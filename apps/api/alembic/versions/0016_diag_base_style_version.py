"""add diagnose_base_style_version_id to style_evolution_proposals

Revision ID: 0016_diag_base_style_version
Revises: 0015_style_evolution_proposals
Create Date: 2026-07-30 00:00:00

Adds an audit-snapshot column recording which WritingStyleVersion's
``description`` was the BASELINE of a diagnosis — i.e. the version the
human picked in the rework modal (defaulting to ``task.style_version_id``
when omitted). See ``docs/style-self-evolution-design.md`` §6.2 / AC-14.

Why a NEW column instead of reusing ``triggered_by_version_id``:
  * ``triggered_by_version_id`` already means the **ArticleVersion** that
    was diagnosed (a run artefact), and the proposal-detail UI reads it
    with that meaning. Overloading it would change an existing contract.
  * The baseline is a **WritingStyleVersion** — a different entity.

The column is nullable + no FK:
  * NULL for rows created before this column existed (history unaffected).
  * No FK so the audit snapshot survives a baseline version's deletion
    (mirrors the ``triggered_by_*`` audit-snapshot design in 0015).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0016_diag_base_style_version"
down_revision: Union[str, None] = "0015_style_evolution_proposals"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "style_evolution_proposals",
        sa.Column(
            "diagnose_base_style_version_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column(
        "style_evolution_proposals",
        "diagnose_base_style_version_id",
    )
