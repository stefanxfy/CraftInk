"""add style_evolution_proposals (self-evolving writing style)

Revision ID: 0015_style_evolution_proposals
Revises: 0014_add_writing_style_versions
Create Date: 2026-07-30 00:00:00

One row per human-triggered style diagnosis (返工勾选「诊断并进化写作风格」).
``root_cause=STYLE`` carries ``proposed_version_id`` → a dormant
``source='AI'`` ``writing_style_versions`` row; ``NON_STYLE`` /
``PARSE_FAILED`` carry NULL. The table ALSO serves as the style's evolution
memory: future diagnoses read a style's recent decided rows so the LLM
avoids re-suggesting rejected directions. See
``docs/style-self-evolution-design.md``.

FK design:

  * ``style_id`` → ``writing_styles.id`` ON DELETE CASCADE: deleting a style
    wipes its evolution history (consistent with version cascade).
  * ``proposed_version_id`` has NO FK: REJECT deletes the dormant candidate
    (§7), and a FK would block that delete. Validity is application-layer.
  * ``triggered_by_{task,review,version}_id`` are immutable audit snapshots
    with NO FK so the memory survives source-row changes.

``root_cause`` / ``status`` are VARCHAR(20) + CHECK (not PG ENUM) for the
same reason ``writing_style_versions.source`` is — adding a value later is a
code-only change with no ``ALTER TYPE`` / orphan-type hazard.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0015_style_evolution_proposals"
down_revision: Union[str, None] = "0014_add_writing_style_versions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "style_evolution_proposals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "style_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("writing_styles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Audit snapshots — no FK (see module docstring).
        sa.Column(
            "triggered_by_task_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "triggered_by_review_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "triggered_by_version_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column(
            "triggered_paragraph_ids",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "root_cause",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'NON_STYLE'"),
        ),
        sa.Column(
            "diagnosis_report", sa.Text(), nullable=False, server_default=sa.text("''")
        ),
        # No FK — REJECT deletes the candidate (§7).
        sa.Column("proposed_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'PENDING'"),
        ),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("decided_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "root_cause IN ('STYLE','NON_STYLE','PARSE_FAILED')",
            name="ck_style_evolution_proposals_root_cause",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING','ACCEPTED','ACCEPTED_EDITED','REJECTED')",
            name="ck_style_evolution_proposals_status",
        ),
    )
    # Composite index for the two hot read paths: the review queue
    # (list_for_style, PENDING-first) and the memory prefix
    # (recent_for_style, decided-only newest-first).
    op.create_index(
        "ix_sep_style_status_created",
        "style_evolution_proposals",
        ["style_id", "status", "created_at"],
    )
    # GRANT to the app role — same rationale as migration 0014 §1b: CREATE
    # TABLE grants nothing to other roles, so without this the app role
    # ``craftink`` hits ``permission denied`` on first query.
    op.execute(
        "GRANT ALL PRIVILEGES ON TABLE style_evolution_proposals TO craftink"
    )


def downgrade() -> None:
    op.drop_index("ix_sep_style_status_created", table_name="style_evolution_proposals")
    op.drop_table("style_evolution_proposals")
