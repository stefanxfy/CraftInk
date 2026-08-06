"""add ON DELETE CASCADE to material_embeddings.chunk_id FK

Revision ID: 0028_material_embeddings_cascade
Revises: 0027_embed_v1024_cutover
Create Date: 2026-08-03 00:00:00

Why this migration exists
-------------------------
The original ``material_embeddings.chunk_id → material_chunks.id`` foreign
key (built in 0002) was declared without ``ON DELETE CASCADE``. The Phase B
SQLAlchemy ORM model (``MaterialEmbeddingORM.chunk_id``) also omitted
``ondelete="CASCADE"`` for the same reason — at the time, embedding rows
were write-once and never re-imported.

Phase B reimport flow needs to delete chunks + embeddings + bm25 atomically
per material. ``bm25_terms.chunk_id`` already has ``ON DELETE CASCADE``
(migration 0026), but the embeddings FK does not — so
``DELETE FROM material_chunks WHERE material_id = ?`` blows up with
``ForeignKeyViolationError: ... material_embeddings_chunk_id_fkey`` on
the first run where any old ``embedding vector(256)`` row is still
attached to a chunk.

Fix
---
Drop the legacy FK and recreate it with ``ON DELETE CASCADE``. This is a
metadata-only change in PostgreSQL — the constraint is rewritten without
touching any rows. Safe to run while the reimport task is in flight
(after the migration commits, the new cascade takes effect for subsequent
``DELETE FROM material_chunks`` statements; in-flight ones hold their
locks until they commit).

Companion: ``app/infrastructure/db/models.py::MaterialEmbeddingORM.chunk_id``
gets the matching ``ondelete="CASCADE"`` so future autogenerate does not
diff this constraint back out.

Pre-conditions
--------------
None. This is a pure schema constraint change.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op


revision: str = "0028_material_embeddings_cascade"
down_revision: Union[str, None] = "0027_embed_v1024_cutover"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# PG generates the constraint name as ``<table>_<col>_fkey`` by default.
# We pin the name here so the DROP can find it deterministically — if a
# future migration renames the constraint, this needs to follow.
FK_NAME = "material_embeddings_chunk_id_fkey"


def upgrade() -> None:
    op.drop_constraint(FK_NAME, "material_embeddings", type_="foreignkey")
    op.create_foreign_key(
        FK_NAME,
        "material_embeddings",
        "material_chunks",
        ["chunk_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    op.drop_constraint(FK_NAME, "material_embeddings", type_="foreignkey")
    op.create_foreign_key(
        FK_NAME,
        "material_embeddings",
        "material_chunks",
        ["chunk_id"],
        ["id"],
    )