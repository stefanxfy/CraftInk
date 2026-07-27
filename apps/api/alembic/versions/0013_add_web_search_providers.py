"""add web_search_provider_configs

Revision ID: 0013_add_web_search_providers
Revises: 0012_add_writing_guidance
Create Date: 2026-07-27 00:00:00

Creates ``web_search_provider_configs`` for the multi-provider web search
feature (Bocha / Tavily / CUSTOM). Mirrors ``llm_provider_configs`` minus the
LLM-specific columns, plus ``count_default`` / ``timeout_seconds`` /
``freshness`` / ``priority``.

  * ``priority`` (0 = default / highest) drives the WebSearchOrchestrator
    failover order; ``is_active`` gates failover candidacy.
  * ``api_key_ciphertext`` holds the AES-GCM ciphertext (ApiKeyCipher) — the
    plaintext key is never persisted.
  * ``preset_key`` is a plain String (not a PG ENUM) so adding a new provider
    preset later is a code-only change (no ALTER TYPE).

Index ``(is_active, priority)`` serves the orchestrator's failover-candidate
lookup (active providers ordered by priority).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0013_add_web_search_providers"
down_revision: Union[str, None] = "0012_add_writing_guidance"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "web_search_provider_configs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("preset_key", sa.String(length=32), nullable=True),
        sa.Column("base_url", sa.String(length=512), nullable=False),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=False),
        sa.Column("count_default", sa.Integer(), nullable=False, server_default="8"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("freshness", sa.String(length=32), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("display_name", name="uq_web_search_provider_display_name"),
    )
    op.create_index(
        "ix_web_search_providers_active_priority",
        "web_search_provider_configs",
        ["is_active", "priority"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_web_search_providers_active_priority",
        table_name="web_search_provider_configs",
    )
    op.drop_table("web_search_provider_configs")
