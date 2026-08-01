"""add sub-stage columns to publish_jobs (三阶段发布流水线重构)

Revision ID: 0021_publish_jobs_substages
Revises: 0020_publish_jobs
Create Date: 2026-08-01 00:00:00

把 ``publish_jobs`` 拆成三阶段 (preprocess / render / publish), 每阶段独立
status / 时间戳 / error 字段。顶层 ``status`` 列保留 (兼容老 job; domain 层
派生新值, 但老行不动 — 老 job 子状态全 NULL, domain 视为 PENDING)。

新字段:
  preprocess: status, started_at, finished_at, images_count, images_failed,
              errors (JSONB), output_dir, error_code, error_message
  render:     status, started_at, finished_at, error_code, error_message
              (theme_id/preview_html/prepared_markdown/beautify_annotations 复用老列)
  publish:    status, started_at, finished_at, error_code, error_message
              (media_id 复用老列)

NOT NULL 字段带 server_default (backfill 老行): status='PENDING', 计数=0,
errors='[]'。其余 nullable (老行无产物/无 error 时为 NULL)。

顶层 ``status`` 老列保留 (原列 String(32), default 'RENDERING'); ORM 层
domain 已改为派生 (PENDING 起步)。老 job 读取时顶层 status 仍是 RENDERING,
domain 构造时会立即用 _derive_top_status 覆盖 → 全 NULL 子状态派生 PENDING。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0021_publish_jobs_substages"
down_revision: Union[str, None] = "0020_publish_jobs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ---- preprocess 子阶段 ----
    op.add_column(
        "publish_jobs",
        sa.Column(
            "preprocess_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'PENDING'"),
        ),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("preprocess_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("preprocess_finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column(
            "preprocess_images_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "publish_jobs",
        sa.Column(
            "preprocess_images_failed",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "publish_jobs",
        sa.Column(
            "preprocess_errors",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("preprocess_output_dir", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("preprocess_error_code", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("preprocess_error_message", sa.Text(), nullable=True),
    )

    # ---- render 子阶段 (产物字段复用老列, 只加 status/时间戳/error) ----
    op.add_column(
        "publish_jobs",
        sa.Column(
            "render_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'PENDING'"),
        ),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("render_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("render_finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("render_error_code", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("render_error_message", sa.Text(), nullable=True),
    )

    # ---- publish 子阶段 (media_id 复用老列, 只加 status/时间戳/error) ----
    op.add_column(
        "publish_jobs",
        sa.Column(
            "publish_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'PENDING'"),
        ),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("publish_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("publish_finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("publish_error_code", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "publish_jobs",
        sa.Column("publish_error_message", sa.Text(), nullable=True),
    )

    # ---- 顶层 status 老列保留; ORM/domain 派生新值, 老行不主动 backfill ----
    # 老 job (子状态全 PENDING) 由 domain _derive_top_status 派生 → PENDING
    # 若想立即把老行的顶层 status 从老值改为 'PENDING', 可加 UPDATE (可选):
    op.execute(
        "UPDATE publish_jobs SET status = 'PENDING' "
        "WHERE status NOT IN ('RENDERING', 'AWAITING_CONFIRM', 'PUBLISHING', 'PUBLISHED', 'FAILED')"
    )


def downgrade() -> None:
    # 反序 drop (按添加倒序)
    op.drop_column("publish_jobs", "publish_error_message")
    op.drop_column("publish_jobs", "publish_error_code")
    op.drop_column("publish_jobs", "publish_finished_at")
    op.drop_column("publish_jobs", "publish_started_at")
    op.drop_column("publish_jobs", "publish_status")

    op.drop_column("publish_jobs", "render_error_message")
    op.drop_column("publish_jobs", "render_error_code")
    op.drop_column("publish_jobs", "render_finished_at")
    op.drop_column("publish_jobs", "render_started_at")
    op.drop_column("publish_jobs", "render_status")

    op.drop_column("publish_jobs", "preprocess_error_message")
    op.drop_column("publish_jobs", "preprocess_error_code")
    op.drop_column("publish_jobs", "preprocess_output_dir")
    op.drop_column("publish_jobs", "preprocess_errors")
    op.drop_column("publish_jobs", "preprocess_images_failed")
    op.drop_column("publish_jobs", "preprocess_images_count")
    op.drop_column("publish_jobs", "preprocess_finished_at")
    op.drop_column("publish_jobs", "preprocess_started_at")
    op.drop_column("publish_jobs", "preprocess_status")