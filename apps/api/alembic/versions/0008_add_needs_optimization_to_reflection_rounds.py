"""add needs_optimization to reflection_rounds (FR-012 / US5)

Revision ID: 0008_needs_optimization
Revises: 0007_drop_citation_feature
Create Date: 2026-07-22 00:00:00

Replaces the ``ai_score >= score_threshold_pass`` stop rule with an
explicit LLM-authored boolean ``needs_optimization`` (true = continue
rewrite, false = stop, send to review). ``ai_score`` is preserved
indefinitely — it still computes, persists, and flows into events /
observability — but the reflection loop's termination logic no longer
gates on it.

Schema:
  - ``reflection_rounds.needs_optimization BOOLEAN NOT NULL DEFAULT true``

The ``DEFAULT true`` is deliberate: every existing row gets ``true`` at
upgrade time without a per-row backfill (matches the "no old-data
migration" constraint — old rows are preserved as-is, treated as "still
needs optimization" which is bounded by ``max_reflection_rounds`` and
the FAILED guard). New rows are populated by the reflect node from the
``CritiqueDraft`` pydantic contract.

Downgrade drops the column.

Revision id shortened to fit ``alembic_version.version_num VARCHAR(32)``
(the codebase's alembic_version table is 32 chars wide; the existing
precedent is ``0006_add_thinking_enabled_to_llm_provider_configs.py``
declaring ``revision = "0006_add_thinking_enabled"`` — short var,
descriptive file name).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0008_needs_optimization"
down_revision: Union[str, None] = "0007_drop_citation_feature"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "reflection_rounds",
        sa.Column(
            "needs_optimization",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("reflection_rounds", "needs_optimization")