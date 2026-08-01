"""add platform_credentials table

Revision ID: 0019_platform_credentials
Revises: 0018_stage_token_usage
Create Date: 2026-08-01 00:00:00

Creates ``platform_credentials`` for 文章发布到平台 (首发: 微信公众号).
Mirrors ``web_search_provider_configs`` (0013):

  * ``app_secret_ciphertext`` 持 AES-GCM ciphertext (ApiKeyCipher) — 明文
    app_secret 永不入库。
  * ``platform`` is plain String (not PG ENUM) so adding 知乎/小红书 later
    is a code-only change (no ALTER TYPE).
  * access_token 不入表 (short-lived, Redis TTL, design §4.4).
  * UniqueConstraint (platform, app_id): 单用户单平台单条.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0019_platform_credentials"
down_revision: Union[str, None] = "0018_stage_token_usage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "platform_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("app_id", sa.String(length=128), nullable=False),
        sa.Column("app_secret_ciphertext", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("platform", "app_id", name="uq_platform_credentials_platform_app_id"),
    )


def downgrade() -> None:
    op.drop_table("platform_credentials")
