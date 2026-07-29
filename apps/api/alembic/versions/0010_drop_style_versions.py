"""drop style version chain + optimization proposals (2026-07)

Revision ID: 0010_drop_style_versions
Revises: 0009_task_run_stages
Create Date: 2026-07-24 00:00:00

.. deprecated:: 2026-07-29
   **This migration's model decision was REVERSED by 0014**
   (``0014_add_writing_style_versions``). The version chain is back;
   ``article_tasks`` again pins a specific version via
   ``style_version_id`` (FK → ``writing_style_versions.id``). This file
   is kept as a HISTORICAL record of the 2026-07-24 deversion and its
   reasoning — do not treat its model assertions as current truth.

Original (2026-07-24) intent below — superseded by 0014:

Collapses the writing-style model to a single mutable row. Drops the
``style_versions`` append-only snapshot chain and the
``style_optimization_proposals`` table, and repoints
``article_tasks.style_version_id`` → ``article_tasks.style_id`` (FK to
``writing_styles.id``). Editing a style's description now takes effect for
every referencing task immediately — there is no per-task snapshot, which
fixes the bug where edits to ``WritingStyle.description`` never reached the
LLM (it was reading the isolated ``StyleVersion.description``).

Why this came back (0014 rationale): the deversion traded one bug
(edits-not-reaching-LLM) for the loss of version history + the ability to
AI-optimize without overwriting. 0014 keeps the *structural* fix that
mattered — the task pins the exact row the drafter reads — but makes that
row a VERSION (immutable snapshot) rather than the group's mutable
description, restoring version history without reintroducing the
dual-source-of-truth bug.

Backfill: each existing task's ``style_id`` is resolved from its pinned
``style_version_id``'s parent ``style_id`` BEFORE ``style_versions`` is
dropped. The two orphan PG enum types (``style_source``, ``proposal_status``)
are dropped explicitly — autogenerate cannot see them once the ORM enum
declarations are gone.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0010_drop_style_versions"
down_revision: Union[str, None] = "0009_task_run_stages"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Add the new style_id column nullable so the backfill can populate it.
    op.add_column(
        "article_tasks",
        sa.Column("style_id", postgresql.UUID(as_uuid=True), nullable=True),
    )

    # 2. Backfill from the pinned version's parent style. MUST run before
    #    DROP TABLE style_versions (the lookup source).
    op.execute(
        """
        UPDATE article_tasks a
           SET style_id = sv.style_id
          FROM style_versions sv
         WHERE sv.id = a.style_version_id
        """
    )

    # 3. Tighten to NOT NULL + FK to writing_styles.
    op.alter_column("article_tasks", "style_id", nullable=False)
    op.create_foreign_key(
        "article_tasks_style_id_fkey",
        "article_tasks",
        "writing_styles",
        ["style_id"],
        ["id"],
    )

    # 4. Drop the old version FK, then the column.
    op.drop_constraint(
        "article_tasks_style_version_id_fkey", "article_tasks", type_="foreignkey"
    )
    op.drop_column("article_tasks", "style_version_id")

    # 5. Drop the version + proposal tables (their FKs / unique constraints
    #    are dropped implicitly with the table).
    op.drop_table("style_versions")
    op.drop_table("style_optimization_proposals")

    # 6. Drop the now-orphan enum types (autogenerate cannot detect these).
    op.execute("DROP TYPE IF EXISTS style_source")
    op.execute("DROP TYPE IF EXISTS proposal_status")


def downgrade() -> None:
    """Structural rollback only — the dropped ``style_versions`` rows are gone,
    so the original ``style_version_id`` cannot be recovered. The schema is
    restored to its pre-migration shape; callers needing real data should
    restore from a backup taken before upgrade.
    """
    style_source = postgresql.ENUM(
        "MANUAL", "EXTRACTED", "OPTIMIZED", create_type=False, name="style_source"
    )
    proposal_status = postgresql.ENUM(
        "PENDING", "ACCEPTED", "REJECTED", create_type=False, name="proposal_status"
    )
    bind = op.get_bind()
    style_source.create(bind, checkfirst=True)
    proposal_status.create(bind, checkfirst=True)

    op.create_table(
        "style_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "style_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("writing_styles.id"),
            nullable=False,
        ),
        sa.Column("version_index", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source", style_source, nullable=False),
        sa.Column("is_locked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("style_id", "version_index"),
    )
    op.create_table(
        "style_optimization_proposals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "source_style_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("writing_styles.id"),
            nullable=False,
        ),
        sa.Column("proposed_description", sa.Text(), nullable=False),
        sa.Column("reason_summary", sa.Text(), nullable=False),
        sa.Column("status", proposal_status, nullable=False, server_default="PENDING"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Recreate the old column + FK (data unrecoverable; left NULL).
    op.add_column(
        "article_tasks",
        sa.Column("style_version_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.drop_constraint("article_tasks_style_id_fkey", "article_tasks", type_="foreignkey")
    op.drop_column("article_tasks", "style_id")
    op.create_foreign_key(
        "article_tasks_style_version_id_fkey",
        "article_tasks",
        "style_versions",
        ["style_version_id"],
        ["id"],
    )
