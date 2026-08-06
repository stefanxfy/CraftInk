"""add embedding_v1024 column + BM25 inverted-index tables (Phase B)

Revision ID: 0026_embed_v1024_bm25
Revises: 0025_chunk_metadata
Create Date: 2026-08-03 00:00:00

Phase B (§4.3.4 / §4.4.1 of docs/knowledge-base-rag-tech-selection.md) replaces
the 256-dim ``HashBasedEmbedder`` with bge-m3 (1024-dim). The migration is
the **双列过渡** (dual-column transition) — the old ``embedding vector(256)``
column stays so the search pipeline keeps working while the new 1024-dim
data is back-filled in the background. Cutover happens in 0027 after
``reimport_all`` finishes and the HNSW index on the new column is built.

What this migration does:

  1. ``material_embeddings.embedding_v1024 vector(1024) NULL`` — the new column.
     Nullable so the column can be added without blocking writes; the backfill
     task flips it to NOT NULL once 100% filled (or 0027 hardens it).
  2. ``word_dictionary`` — jieba BM25 word dictionary (word_id, word_text, df).
  3. ``bm25_terms`` — inverted index (word_id, chunk_id, tf) with composite PK.
  4. Indexes on bm25(word_id) and bm25(chunk_id) for query-time scans.
  5. Index on word_dictionary(word_text) for fast IDF lookup on insert.

What it does NOT do (deferred to B5 / B8):

  - HNSW index on embedding_v1024 — built after re-import fills the column
    (an empty HNSW index wastes work and slows backfill).
  - Drop of the old 256-dim column — that's 0027's job after cutover.

GB 级素材 / 大批量重导    时的注意事项:
  - 大表 ALTER TABLE ADD COLUMN 在 PG 11+ 是 metadata-only(无全表重写),
    但旧 256 维 HNSW 索引会短暂失效(检索降级为顺序扫描),直到 B8 重新建。
  - bm25_terms 表预期 10 万 chunk × ~150 词 = 1500 万行(reimport 后);建表
    时不预建 INDEX(数据少时索引开销远大于收益),补数据完成后用单独的
    CREATE INDEX CONCURRENTLY(避免锁表)。
"""
from __future__ import annotations

from typing import Sequence, Union

from sqlalchemy.dialects.postgresql import UUID

from alembic import op
import sqlalchemy as sa


revision: str = "0026_embed_v1024_bm25"
down_revision: Union[str, None] = "0025_chunk_metadata"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Relax the old NOT NULL on ``embedding`` so reimport can write only
    #    the new 1024-dim column. The old 256-dim rows are still readable
    #    for the dual-column transition window.
    op.execute("ALTER TABLE material_embeddings ALTER COLUMN embedding DROP NOT NULL")

    # 2. Add 1024-dim column. Nullable during transition; will flip to
    #    NOT NULL in 0027 once reimport completes.
    op.execute("ALTER TABLE material_embeddings ADD COLUMN embedding_v1024 vector(1024)")

    # 2. word_dictionary — jieba BM25 word dictionary.
    op.create_table(
        "word_dictionary",
        sa.Column(
            "word_id",
            sa.BigInteger(),
            sa.Identity(always=False),
            primary_key=True,
        ),
        sa.Column("word_text", sa.Text(), nullable=False, unique=True),
        sa.Column(
            "df",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    # 3. bm25_terms — inverted index (word_id, chunk_id, tf).
    op.create_table(
        "bm25_terms",
        sa.Column("word_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "chunk_id",
            UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column("tf", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["word_id"],
            ["word_dictionary.word_id"],
            name="fk_bm25_terms_word_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["chunk_id"],
            ["material_chunks.id"],
            name="fk_bm25_terms_chunk_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("word_id", "chunk_id", name="pk_bm25_terms"),
    )

    # 4. Indexes for query-time scans.
    # NOTE: not CONCURRENTLY here — fresh empty table, no production traffic.
    op.create_index(
        "idx_bm25_word",
        "bm25_terms",
        ["word_id"],
    )
    op.create_index(
        "idx_bm25_chunk",
        "bm25_terms",
        ["chunk_id"],
    )
    op.create_index(
        "idx_word_dict_text",
        "word_dictionary",
        ["word_text"],
        unique=True,  # mirrors the unique constraint but explicit
    )


def downgrade() -> None:
    # Revert in reverse order: indexes, bm25, word_dictionary, v1024 column.
    op.drop_index("idx_word_dict_text", table_name="word_dictionary")
    op.drop_index("idx_bm25_chunk", table_name="bm25_terms")
    op.drop_index("idx_bm25_word", table_name="bm25_terms")
    op.drop_table("bm25_terms")
    op.drop_table("word_dictionary")
    op.execute("ALTER TABLE material_embeddings DROP COLUMN embedding_v1024")
    # M2 (2026-08-03): restore the NOT NULL constraint on the legacy
    # ``embedding`` column that upgrade() dropped. Rows left NULL during
    # the dual-column transition (reimport wrote only embedding_v1024)
    # get a zero-vector placeholder so SET NOT NULL succeeds — the
    # original 256-dim vectors are unrecoverable, but the schema is
    # restored. Operators needing real values must re-embed first.
    zero_vec = "[" + ",".join(["0"] * 256) + "]"
    op.execute(f"UPDATE material_embeddings SET embedding = '{zero_vec}' WHERE embedding IS NULL")
    op.execute("ALTER TABLE material_embeddings ALTER COLUMN embedding SET NOT NULL")
