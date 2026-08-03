"""create image_styles table (文生图风格配置)

Revision ID: 0024_image_styles
Revises: 0023_modality_settings
Create Date: 2026-08-02 00:00:00

文生图提示词模板:每条记录风格名、用途(COVER 封面图 / BODY 正文图 /
GENERAL 通用)、完整提示词、可选尺寸。纯配置 CRUD,不集成文生图 API
(后续用风格的 prompt 让 AI 扩写出带主题元素的 prompt 再调文生图)。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID


revision: str = "0024_image_styles"
down_revision: Union[str, None] = "0023_modality_settings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "image_styles",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("aspect_ratio", sa.String(length=16), nullable=True),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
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
        sa.UniqueConstraint("name", name="uq_image_styles_name"),
    )


def downgrade() -> None:
    op.drop_table("image_styles")
