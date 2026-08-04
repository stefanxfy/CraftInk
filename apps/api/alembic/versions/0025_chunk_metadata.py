"""add chunk_metadata JSONB column to material_chunks

Revision ID: 0025_chunk_metadata
Revises: 0024_image_styles
Create Date: 2026-08-03 00:00:00

为 material_chunks 增加 chunk_metadata JSONB 列(默认 '{}'),存代码 chunk 的
结构化元数据:file_path / language / symbol_name / symbol_kind /
start_line / end_line / parent_symbol(见 docs/knowledge-base-rag-tech-selection.md §3.7)。
文本 chunk 留空 dict。

注意:列名用 chunk_metadata 而非 metadata —— "metadata" 是 SQLAlchemy
Declarative API 的保留属性名,不能用作 ORM 字段名。

此列必须先于 tree-sitter 代码分片(Phase A3)存在,否则代码 chunk 的
符号级元数据无处落库。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0025_chunk_metadata"
down_revision: Union[str, None] = "0024_image_styles"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "material_chunks",
        sa.Column(
            "chunk_metadata",
            sa.JSON().with_variant(sa.dialects.postgresql.JSONB(), "postgresql"),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("material_chunks", "chunk_metadata")
