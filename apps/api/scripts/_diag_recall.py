#!/usr/bin/env python3
"""Diagnostic probe — bypass the R5/R6 absorb in recall_and_fuse and
call DenseRetriever.recall / BM25Retriever.recall DIRECTLY so the real
exception surfaces (instead of being swallowed into an empty ranking).

Run:  .venv/bin/python scripts/_diag_recall.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import traceback
import uuid

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_API_ROOT = os.path.dirname(_SCRIPT_DIR)
if _API_ROOT not in sys.path:
    sys.path.insert(0, _API_ROOT)

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapters.knowledge.embedding_service import EmbeddingService
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.adapters.retrieval.bm25_retriever import BM25Retriever
from app.adapters.retrieval.dense_retriever import DenseRetriever
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.core.settings import get_settings


async def main() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    # Register the bge-m3 embedder the same way the api process does at
    # startup (app/main.py ~L124). Without this, EmbeddingService.default()
    # raises RuntimeError in this standalone process.
    from app.adapters.knowledge.bge_m3_embedder import BgeM3Embedder

    print("loading bge-m3 (first call lazy-loads ~30-60s)...")
    embedder = BgeM3Embedder()
    EmbeddingService.set_default(embedder)
    svc = EmbeddingService.default()
    print(f"embedder: {svc.model_name}  dim={svc.dimension}")

    async with factory() as session:
        # 0. Sanity: how many chunks / embeddings / bm25 terms exist at all?
        for label, sql in [
            ("chunks", "SELECT COUNT(*) FROM material_chunks"),
            ("embeddings_v1024", "SELECT COUNT(*) FROM material_embeddings WHERE embedding_v1024 IS NOT NULL"),
            ("embeddings_total", "SELECT COUNT(*) FROM material_embeddings"),
            ("bm25_terms", "SELECT COUNT(*) FROM bm25_terms"),
            ("word_dict", "SELECT COUNT(*) FROM word_dictionary"),
        ]:
            n = (await session.execute(text(sql))).scalar()
            print(f"  {label}: {n}")

        # Pick one material + a query word from its name.
        row = (await session.execute(
            text("SELECT m.id, m.name FROM materials m "
                 "WHERE m.status='READY' ORDER BY m.created_at DESC LIMIT 1")
        )).mappings().first()
        print(f"\nsample material: {dict(row)}")
        mid = uuid.UUID(str(row["id"]))
        query_word = str(row["name"]).split("-")[0].split("_")[0] or "test"
        print(f"query_word: {query_word!r}   material_id: {mid}")

        repo = MaterialRepositoryImpl(session)
        scope = ScopeFilter()  # whole corpus

        # 1. Dense recall DIRECTLY (no absorb).
        print("\n=== DenseRetriever.recall (direct) ===")
        dense = DenseRetriever(session, repo, embedder)
        try:
            chunks = await dense.recall(query_word, scope, top_n=10)
            print(f"  dense returned {len(chunks)} chunks")
            for c in chunks[:3]:
                print(f"    - dist={c.distance:.4f} mid={c.material_id} {c.content_md[:50]!r}")
        except Exception as e:
            print(f"  dense RAISED: {type(e).__name__}: {e}")
            traceback.print_exc()

        # 1b. Raw repo vector search (bypass the SET LOCAL + retriever).
        print("\n=== repo.search_chunks_by_vector (raw) ===")
        try:
            vecs = embedder.embed([query_word])
            vec = vecs[0]
            print(f"  embed dim={len(vec)} |v|={sum(x*x for x in vec)**.5:.4f}")
            rows = await repo.search_chunks_by_vector(vec, material_ids=None, limit=5)
            print(f"  raw vector search returned {len(rows)} rows")
        except Exception as e:
            print(f"  raw vector search RAISED: {type(e).__name__}: {e}")
            traceback.print_exc()

        # 2. BM25 recall DIRECTLY.
        print("\n=== BM25Retriever.recall (direct) ===")
        from app.adapters.knowledge.bm25_tokeniser import tokenise_for_bm25
        toks = tokenise_for_bm25(query_word)
        print(f"  tokens for {query_word!r}: {toks}")
        bm25 = BM25Retriever(repo)
        try:
            chunks = await bm25.recall(query_word, scope, top_n=10)
            print(f"  bm25 returned {len(chunks)} chunks")
            for c in chunks[:3]:
                print(f"    - score={getattr(c,'bm25_score',None)} mid={c.material_id} {c.content_md[:50]!r}")
        except Exception as e:
            print(f"  bm25 RAISED: {type(e).__name__}: {e}")
            traceback.print_exc()

        # 2b. Raw BM25 SQL.
        print("\n=== repo.search_bm25 (raw) ===")
        try:
            rows = await repo.search_bm25(toks, material_ids=None, limit=5)
            print(f"  raw bm25 search returned {len(rows)} rows")
        except Exception as e:
            print(f"  raw bm25 RAISED: {type(e).__name__}: {e}")
            traceback.print_exc()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
