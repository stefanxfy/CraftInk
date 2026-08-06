"""cutover: v1024 column becomes the only embedding column (Phase B / B8)

Revision ID: 0027_embed_v1024_cutover
Revises: 0026_embed_v1024_bm25
Create Date: 2026-08-03 00:00:00

Phase B dual-column transition (0026 → 0027). See
[docs/knowledge-base-rag-tech-selection.md §4.4.1](../docs/knowledge-base-rag-tech-selection.md).

Pre-conditions (enforced here, not auto-healed):
  1. Every ``material_embeddings`` row has ``embedding_v1024`` populated.
     The cutover refuses to run if any row still has NULL — that means
     reimport_all (B6) hasn't finished, and cutting over would silently
     zero out search.
  2. The operator must have run ``reimport_all_materials`` to completion
     OR explicitly opted in via ``--yes-i-know`` style argument (not
     exposed here — the migration will just refuse).

What this migration does:

  1. Drop the old HNSW index on ``embedding`` (built in 0004).
  2. Build a new HNSW index on ``embedding_v1024`` using the same
     ``vector_cosine_ops`` opclass.
  3. Make ``embedding_v1024`` NOT NULL (the dual-column transition
     window is over).
  4. Drop the legacy ``embedding`` column.

After this migration, the search code path
(``KnowledgeRepository.search_chunks_by_vector``) needs no changes — it
was already updated in B6 to use the 1024-dim column during the
transition window.

Alembic ``op.execute`` is used for the safety check rather than a Python
``op.alter_column`` because we want one atomic transaction to abort if
the pre-condition fails.
"""
from __future__ import annotations

from typing import Sequence, Union

from sqlalchemy import text

from alembic import op


revision: str = "0027_embed_v1024_cutover"
down_revision: Union[str, None] = "0026_embed_v1024_bm25"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()

    # 1. Pre-condition: every row has embedding_v1024 populated.
    null_count = bind.execute(
        text("SELECT count(*) FROM material_embeddings WHERE embedding_v1024 IS NULL")
    ).scalar()
    if null_count and int(null_count) > 0:
        raise RuntimeError(
            f"0027 cutover refused: {null_count} rows still have embedding_v1024 IS NULL. "
            "Run reimport_all_materials (B6 celery task) to back-fill, then retry."
        )

    # 2. Drop the legacy 256-dim HNSW index (built in 0004). Safe to run
    #    inside the migration transaction — DROP INDEX takes a brief
    #    AccessExclusiveLock that's compatible with the empty/quiet state
    #    expected post-reimport.
    op.execute("DROP INDEX IF EXISTS ix_material_embeddings_hnsw")

    # 3. Build the new HNSW index on the 1024-dim column using CONCURRENTLY
    #    so the reimport task can keep writing rows while the index builds.
    #    CONCURRENTLY cannot run inside a transaction block, so we
    #    drop into an autocommit block for this single statement. See:
    #    https://www.postgresql.org/docs/current/sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_material_embeddings_v1024_hnsw "
            "ON material_embeddings USING hnsw (embedding_v1024 vector_cosine_ops)"
        )

    # 4. Hardening: embedding_v1024 is now NOT NULL. Back inside the
    #    outer transaction for the schema-qualifying ops.
    op.execute("ALTER TABLE material_embeddings ALTER COLUMN embedding_v1024 SET NOT NULL")

    # 5. Drop the legacy 256-dim column. The FK + HNSW index are gone,
    #    so this is a quick metadata change.
    op.execute("ALTER TABLE material_embeddings DROP COLUMN embedding")


def downgrade() -> None:
    # M3 (2026-08-03): re-create the 256-dim column. The previous
    # ``NOT NULL DEFAULT '[]'`` was broken — pgvector rejects a 0-dim
    # literal ('[]') for a vector(256) column, so ADD COLUMN failed on
    # any non-empty table. Now: add nullable, backfill a zero vector,
    # then SET NOT NULL. Real values are unrecoverable (operator's job).
    zero_vec = "[" + ",".join(["0"] * 256) + "]"
    op.execute("ALTER TABLE material_embeddings ADD COLUMN embedding vector(256)")
    op.execute(f"UPDATE material_embeddings SET embedding = '{zero_vec}'")
    op.execute("ALTER TABLE material_embeddings ALTER COLUMN embedding SET NOT NULL")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_material_embeddings_hnsw "
        "ON material_embeddings USING hnsw (embedding vector_cosine_ops)"
    )
    # Drop the 1024-dim index but NOT the column (downgrade is best-effort).
    op.execute("DROP INDEX IF EXISTS ix_material_embeddings_v1024_hnsw")
    op.execute("ALTER TABLE material_embeddings ALTER COLUMN embedding_v1024 DROP NOT NULL")
