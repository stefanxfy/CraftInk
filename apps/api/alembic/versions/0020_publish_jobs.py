"""add publish_jobs table

Revision ID: 0020_publish_jobs
Revises: 0019_platform_credentials
Create Date: 2026-08-01 00:00:00

Creates ``publish_jobs`` for 文章发布 (方案 A, 独立 PublishJob, 不侵入
ArticleTask 状态机 — design §3.2/§5.1). ``article_version_id`` / ``task_id``
纯 UUID (不加 FK); ``beautify_annotations`` 用 JSON (Phase 4 LLM 美化标注).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0020_publish_jobs"
down_revision: Union[str, None] = "0019_platform_credentials"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "publish_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("article_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False, server_default="wechat"),
        sa.Column("theme_id", sa.String(length=64), nullable=False, server_default="moyu-green"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="RENDERING"),
        sa.Column("prepared_markdown", sa.Text(), nullable=True),
        sa.Column("preview_html", sa.Text(), nullable=True),
        sa.Column("beautify_annotations", sa.JSON(), nullable=True),
        sa.Column("cover_src", sa.Text(), nullable=True),
        sa.Column("media_id", sa.String(length=128), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("celery_task_id", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_publish_jobs_version",
        "publish_jobs",
        ["article_version_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_publish_jobs_version", table_name="publish_jobs")
    op.drop_table("publish_jobs")
