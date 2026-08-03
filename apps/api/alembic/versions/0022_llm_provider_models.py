"""add models JSONB column to llm_provider_configs (四类多模型配置)

Revision ID: 0022_llm_provider_models
Revises: 0021_publish_jobs_substages
Create Date: 2026-08-02 00:00:00

把"一条配置绑单个模型"升级为"一条服务商配置下挂 文本/图像/视频/语音
四类多模型"。新增 ``models`` JSONB 列;旧 ``model_name`` 列**保留**,
降级为"默认文本模型"派生冗余 —— 由 domain ``LlmProviderConfig.__post_init__``
与 ``models`` 的第一个 active TEXT entry 保持同步。这样文本 chat 调用链
(``factory.build_chat_model`` 仍读 ``config.model_name``)与 ~25 处测试构造
零改动。

backfill: 把旧 ``model_name`` 值迁成一条
``{modality:'TEXT', model_name:<旧值>, display_name:<旧值>, is_active:true}``
entry,保证旧配置升级后仍可用于文本 chat。
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0022_llm_provider_models"
down_revision: Union[str, None] = "0021_publish_jobs_substages"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. 新增 models JSONB 列(默认空数组)
    op.add_column(
        "llm_provider_configs",
        sa.Column(
            "models",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )
    # 2. backfill: 旧 model_name -> 一条 TEXT entry(保留 model_name 列不动)
    op.execute(
        """
        UPDATE llm_provider_configs
        SET models = jsonb_build_array(
              jsonb_build_object(
                'modality', 'TEXT',
                'model_name', model_name,
                'is_active', true
              )
        )
        WHERE model_name IS NOT NULL AND model_name <> ''
        """
    )


def downgrade() -> None:
    # model_name 列从未删除, downgrade 只需 drop models 列
    op.drop_column("llm_provider_configs", "models")
