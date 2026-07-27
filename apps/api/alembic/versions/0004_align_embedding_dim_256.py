"""align material_embeddings.embedding to Vector(256)

Revision ID: 0004_align_embedding_dim_256
Revises: 0003_add_celery_task_id
Create Date: 2026-07-20 00:00:00

Resolves a latent dimension mismatch: ``MaterialEmbeddingORM.embedding``
was declared ``Vector(1536)`` (OpenAI text-embedding-3-small default) but
the default ``HashBasedEmbedder`` in ``adapters/knowledge/embedding_service``
produces 256-dim vectors. Searching with the wrong dimension would fail
at the pgvector operator.

US5 (Phase 7) needs ANN search to actually work; the column is aligned
to 256 here so ``HashBasedEmbedder`` can be the source of truth for
embeddings until a real OpenAI embedder drops in (US7 polish).

If the table is non-empty, this migration drops existing rows — the
embeddings are derived deterministically and re-deriving them after a
column type change is the only safe path (pgvector cannot cast vectors
of one dimension to another).
"""
from __future__ import annotations

from typing import Sequence, Union

from sqlalchemy import text

from alembic import op


revision: str = "0004_align_embedding_dim_256"
down_revision: Union[str, None] = "0003_add_celery_task_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # TRUNCATE first so we never try to cast incompatible vectors. The
    # table is unused on local dev and pre-prod; on a populated prod
    # instance, run a backfill script that re-derives embeddings with the
    # 256-dim model before applying this migration.
    op.execute("TRUNCATE TABLE material_embeddings")
    op.execute("ALTER TABLE material_embeddings ALTER COLUMN embedding TYPE vector(256)")
    # The HNSW index was created against vector(1536); rebuild it.
    op.execute("DROP INDEX IF EXISTS ix_material_embeddings_hnsw")
    op.execute(
        "CREATE INDEX ix_material_embeddings_hnsw "
        "ON material_embeddings USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    # Revert to 1536 only if you intend to re-embed every chunk with a
    # 1536-dim model. Left here as a no-op so the downgrade is explicit.
    raise NotImplementedError(
        "Downgrade to Vector(1536) requires a re-embed backfill; not auto-reversible."
    )