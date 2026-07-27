"""drop paragraph_citations + citation_source_type (phase 2)

Revision ID: 0007_drop_citation_feature
Revises: 0006_add_thinking_enabled
Create Date: 2026-07-22 00:00:00

Phase 2 of the system-prompt refactor: removes the per-paragraph chunk
citation feature (FR-011 paragraph↔chunk linkage + SC-002 ≥90% coverage
constraint + the ``CitationPanel`` UI). Articles now only carry
article-level ``task.selected_material_ids`` — the user doesn't need
paragraph-level citation traces.

Concretely drops:
  - the ``paragraph_citations`` table (FK → paragraphs.id)
  - the ``citation_source_type`` SAEnum (``MATERIAL_CHUNK`` /
    ``WEB_SOURCE``) — only that table used it

Out of scope (kept for future use):
  - ``web_sources`` table + WebSource ORM (orphaned but reserved)

Downgrade rebuilds the schema exactly as ``0002_init_schema.py`` declared
it so an emergency rollback can recover the data, but the application
code no longer reads/writes these tables after this migration. Any rows
already persisted are dropped — make sure to back up before downgrading.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0007_drop_citation_feature"
down_revision: Union[str, None] = "0006_add_thinking_enabled"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_table("paragraph_citations")
    # The enum was only referenced by paragraph_citations.source_type;
    # drop it now that the table is gone. PostgreSQL keeps the type as
    # a separate object so we need an explicit DROP TYPE.
    op.execute("DROP TYPE IF EXISTS citation_source_type")


def downgrade() -> None:
    # Recreate the enum + table per the 0002 schema. Mirror 0002's
    # definition so a rollback lands on an equivalent structure (no
    # data is recovered — the rows were dropped in upgrade).
    citation_source_type = postgresql.ENUM(
        "MATERIAL_CHUNK", "WEB_SOURCE", name="citation_source_type"
    )
    citation_source_type.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "paragraph_citations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "paragraph_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("paragraphs.id", name="fk_paragraph_citations_paragraph_id_paragraphs"),
            nullable=False,
        ),
        sa.Column(
            "source_type",
            postgresql.ENUM(
                "MATERIAL_CHUNK", "WEB_SOURCE", name="citation_source_type", create_type=False
            ),
            nullable=False,
        ),
        sa.Column("material_chunk_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("web_source_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("quote_text", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )