"""模态化 LlmProviderConfig: 加 modality + settings, 删 chat 参数列

Revision ID: 0023_modality_settings
Revises: 0022_llm_provider_models
Create Date: 2026-08-02 00:00:00

把"一条配置跨多模态"改成"**一条配置一模态**"。新增 ``modality``
(TEXT/IMAGE/VIDEO/AUDIO) + ``settings``(JSON, 该模态特有配置) 列;
chat 参数(temperature/max_tokens/timeout/thinking)从服务商级结构化列
下沉到 TEXT 配置的 ``settings``;``models`` 从 [{modality,model_name,
is_active}] 退化为 [model_name](同模态模型名列表, list[str])。

现有数据(0022 后)每条配置 models 都是单个 TEXT entry, 迁移:
  - modality = models[0].modality (TEXT)
  - settings = {temperature(‰→float), max_tokens, thinking_enabled, timeout}
  - models   = [model_name]  (提取名)
  - drop     temperature/max_tokens/timeout_seconds/thinking_enabled 列
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0023_modality_settings"
down_revision: Union[str, None] = "0022_llm_provider_models"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. 加 modality + settings 列
    op.add_column(
        "llm_provider_configs",
        sa.Column("modality", sa.String(length=16), nullable=False, server_default="TEXT"),
    )
    op.add_column(
        "llm_provider_configs",
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    # 2. 数据迁移:modality 取 models[0].modality;settings 搬 chat 参数
    #    (temperature 存储为 ‰ integer → settings.temperature 存 float)
    op.execute(
        """
        UPDATE llm_provider_configs SET
          modality = COALESCE(models->0->>'modality', 'TEXT'),
          settings = jsonb_build_object(
            'temperature', temperature::numeric / 1000.0,
            'max_tokens', max_tokens,
            'thinking_enabled', thinking_enabled,
            'timeout_seconds', timeout_seconds
          )
        """
    )
    # 3. models: [{modality,model_name,is_active}] → [model_name]
    op.execute(
        """
        UPDATE llm_provider_configs SET
          models = COALESCE(
            (SELECT jsonb_agg(elem->>'model_name') FROM jsonb_array_elements(models) AS elem),
            '[]'::jsonb
          )
        """
    )
    # 4. drop chat 参数列(已搬进 settings)
    op.drop_column("llm_provider_configs", "temperature")
    op.drop_column("llm_provider_configs", "max_tokens")
    op.drop_column("llm_provider_configs", "timeout_seconds")
    op.drop_column("llm_provider_configs", "thinking_enabled")


def downgrade() -> None:
    # 破坏性还原:加回 chat 参数列(NOT NULL 带 server_default), 从 settings 反取。
    # models 已是 [str], 无法完美还原成 [{modality,...}] —— 仅还原 chat 列 + 删 modality/settings。
    op.add_column(
        "llm_provider_configs",
        sa.Column("temperature", sa.Integer(), nullable=False, server_default=sa.text("700")),
    )
    op.add_column(
        "llm_provider_configs",
        sa.Column("max_tokens", sa.Integer(), nullable=False, server_default=sa.text("2048")),
    )
    op.add_column(
        "llm_provider_configs",
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default=sa.text("60")),
    )
    op.add_column(
        "llm_provider_configs",
        sa.Column("thinking_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.execute(
        """
        UPDATE llm_provider_configs SET
          temperature = COALESCE(((settings->>'temperature')::numeric * 1000)::integer, 700),
          max_tokens = COALESCE((settings->>'max_tokens')::integer, 2048),
          timeout_seconds = COALESCE((settings->>'timeout_seconds')::integer, 60),
          thinking_enabled = COALESCE((settings->>'thinking_enabled')::boolean, true)
        """
    )
    op.drop_column("llm_provider_configs", "settings")
    op.drop_column("llm_provider_configs", "modality")
