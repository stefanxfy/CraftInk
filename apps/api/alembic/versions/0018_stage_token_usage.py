"""stage token usage: per-stage prompt/completion/total/cached columns

Revision ID: 0018_stage_token_usage
Revises: 0017_normalize_paragraph_content
Create Date: 2026-07-31 00:00:00

Adds four nullable Integer columns to ``task_run_stages`` so each stage
row carries its own token consumption (输入/输出/合计/缓存命中) — surfaced
in the task-detail 实时进度 timeline beside the elapsed time. Populated by
``finish_stage`` from the actor's usage dict (``usage_from`` /
``_merge_usage``); historical rows and RUNNING stages stay NULL and the UI
simply omits the token chip (``total_tokens > 0`` guard).

Nullable + no default keeps the backfill trivial (NULL on existing rows)
and the downgrade a clean drop.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0018_stage_token_usage"
down_revision: Union[str, None] = "0017_normalize_paragraph_content"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLE = "task_run_stages"
# 输入 / 输出 / 合计 / 缓存命中.
_COLS = ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens")


def upgrade() -> None:
    for col in _COLS:
        op.add_column(_TABLE, sa.Column(col, sa.Integer(), nullable=True))


def downgrade() -> None:
    for col in reversed(_COLS):
        op.drop_column(_TABLE, col)
