"""task_run_stages: refresh-resilient per-actor stage timeline (2026-07)

Revision ID: 0009_task_run_stages
Revises: 0003_add_materials_payload_cache
Create Date: 2026-07-24 00:00:00

Adds the ``task_run_stages`` table — one row per actor invocation
(DRAFT / REFLECT_n / REWRITE_n / REVIEW) in a TaskRun, persisting the
model's CoT (``reasoning_content``) + a ``result_summary`` JSONB so the UI
can rebuild the stage timeline after a page refresh (the prior
``TaskLiveRunPanel`` lost all progress on reload because it kept events in
component state only) and let the user expand each stage to inspect the
reasoning + outputs.

No redaction on this path: single-user project (user decision 2026-07).
The legacy redaction seam on ``ReflectionRound`` free-form fields is
untouched — it never touches ``reasoning_content``, which arrives via
``AIMessage.additional_kwargs["reasoning_content"]`` after provider
normalization.

Revision id kept short to fit ``alembic_version.version_num VARCHAR(32)``
(see the 0008 migration header for the same constraint; short var,
descriptive file name).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0009_task_run_stages"
down_revision: Union[str, None] = "0003_add_materials_payload_cache"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()

    # Mirror the ORM's SAEnum column types (models.py TaskRunStageORM). The
    # migration creates the PG enum types explicitly (create_type=False +
    # .create()) and the ORM declares them by name — the two align via
    # ``name=``.
    stage_type_enum = postgresql.ENUM(
        "DRAFT", "REFLECT", "REWRITE", "REVIEW",
        create_type=False, name="task_run_stage_type",
    )
    stage_status_enum = postgresql.ENUM(
        "RUNNING", "COMPLETED", "FAILED", "SKIPPED",
        create_type=False, name="task_run_stage_status",
    )
    stage_type_enum.create(bind, checkfirst=True)
    stage_status_enum.create(bind, checkfirst=True)

    op.create_table(
        "task_run_stages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("task_runs.id"),
            nullable=False,
        ),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("article_tasks.id"),
            nullable=False,
        ),
        sa.Column("stage_key", sa.String(length=64), nullable=False),
        sa.Column("stage_type", stage_type_enum, nullable=False),
        sa.Column(
            "status", stage_status_enum, nullable=False, server_default="RUNNING"
        ),
        sa.Column("round_index", sa.Integer(), nullable=True),
        sa.Column("reasoning_content", sa.Text(), nullable=True),
        sa.Column(
            "result_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("article_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reflection_round_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("elapsed_ms", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("run_id", "stage_key"),
    )
    op.create_index("ix_task_run_stages_run_id", "task_run_stages", ["run_id"])
    op.create_index("ix_task_run_stages_task_id", "task_run_stages", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_task_run_stages_task_id", table_name="task_run_stages")
    op.drop_index("ix_task_run_stages_run_id", table_name="task_run_stages")
    op.drop_table("task_run_stages")
    op.execute("DROP TYPE IF EXISTS task_run_stage_status")
    op.execute("DROP TYPE IF EXISTS task_run_stage_type")
