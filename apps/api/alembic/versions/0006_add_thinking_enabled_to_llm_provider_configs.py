"""add thinking_enabled to llm_provider_configs

Revision ID: 0006_add_thinking_enabled
Revises: 0005_llm_provider_set_null
Create Date: 2026-07-20 00:00:00

Adds a per-config ``thinking_enabled`` flag (default ON) so admins can
opt out of GLM-family CoT on a per-model basis. Pairs with the
``OpenAiCompatibleProvider`` constructor change that wires this flag
into the upstream ``thinking`` field whenever the calling node leaves
``request.thinking`` unset.

Why we default to ON: reasoning models like GLM-5.x are designed to
plan / self-criticize in CoT before emitting the final answer; turning
thinking off silently reverts them to short, lower-quality outputs.
Admin's responsibility to flip the flag off for legacy non-reasoning
models (the upstream will return ``400`` if a non-CoT model rejects the
field — already covered by the existing ``UPSTREAM_BAD_REQUEST`` arm
in :mod:`app.adapters.llm.openai_compatible`).

Migration is purely additive: existing rows get ``thinking_enabled =
TRUE`` thanks to the ``server_default``. Downgrade is data-destructive
on rows whose value has been explicitly set to ``FALSE``.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006_add_thinking_enabled"
down_revision: Union[str, None] = "0005_llm_provider_set_null"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "llm_provider_configs",
        sa.Column(
            "thinking_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    # Drop the column. Any rows where thinking_enabled was explicitly
    # set to FALSE lose that preference on downgrade.
    op.drop_column("llm_provider_configs", "thinking_enabled")
