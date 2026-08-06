#!/usr/bin/env python3
"""Diagnostic — does BgeReranker.compute_scores actually work in this
process, and does HybridRetriever.rerank attach scores? Bypasses the
route so we see the raw exception instead of the R5 silent degrade.
"""
from __future__ import annotations

import asyncio
import os
import sys
import traceback

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_API_ROOT = os.path.dirname(_SCRIPT_DIR)
if _API_ROOT not in sys.path:
    sys.path.insert(0, _API_ROOT)

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapters.knowledge.bge_m3_embedder import BgeM3Embedder
from app.adapters.knowledge.embedding_service import EmbeddingService
from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.adapters.retrieval.bge_reranker import BgeReranker
from app.adapters.retrieval.bm25_retriever import BM25Retriever
from app.adapters.retrieval.dense_retriever import DenseRetriever
from app.adapters.retrieval.hybrid_retriever import HybridRetriever
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.core.settings import get_settings


async def main() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    EmbeddingService.set_default(BgeM3Embedder())
    embedder = EmbeddingService.default()
    print(f"embedder: {embedder.model_name} dim={embedder.dimension}")

    # --- 1. Test BgeReranker.compute_scores in isolation ---
    print("\n=== BgeReranker.compute_scores (direct) ===")
    rr = BgeReranker()
    try:
        scores = rr.compute_scores("LangGraph 状态机", ["状态机的全局状态变量", "完全无关的天气内容"])
        print(f"  scores: {scores}  (type {type(scores).__name__})")
    except Exception as e:
        print(f"  compute_scores RAISED: {type(e).__name__}: {e}")
        traceback.print_exc()

    # --- 2. Full hybrid path: does rerank attach rerank_score? ---
    print("\n=== HybridRetriever.recall_and_fuse + rerank (direct) ===")
    async with factory() as session:
        repo = MaterialRepositoryImpl(session)
        hybrid = HybridRetriever(
            dense=DenseRetriever(session, repo, embedder),
            bm25=BM25Retriever(repo),
            reranker=rr,
        )
        try:
            pool = await hybrid.recall_and_fuse(
                ["subgraph 构建"], ScopeFilter(), pool_top_n=20
            )
            print(f"  pool: {len(pool)} chunks (rrf set on all: "
                  f"{all(c.rrf_score > 0 for c in pool)})")
            print(f"  pool[0] rerank_score before rerank: {pool[0].rerank_score}")

            ranked = await hybrid.rerank("subgraph 构建", pool, top_k=5)
            print(f"  ranked: {len(ranked)} chunks")
            for c in ranked:
                print(f"    rrf={c.rrf_score:.4f} rerank={c.rerank_score} "
                      f"dist={c.distance} :: {c.content_md[:40]!r}")
            has_scores = [c for c in ranked if c.rerank_score is not None]
            print(f"  → chunks WITH rerank_score: {len(has_scores)}/{len(ranked)}")
        except Exception as e:
            print(f"  hybrid path RAISED: {type(e).__name__}: {e}")
            traceback.print_exc()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
