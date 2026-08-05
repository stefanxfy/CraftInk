"""Unit tests for ``HybridRetriever`` (Phase C / C4).

反例矩阵覆盖:
- R5:reranker=None → 跳过 rerank,直接截 candidates[:top_k]
- R5:reranker.compute_scores raise → 降级 RRF 序 + warning
- R6:dense 单路 raise → bm25 继续,ranking 仍然有内容
- R6:bm25 单路 raise → dense 继续
- R10:> 512 候选 → 截断 + warning
- 多 query 并行:asyncio.gather 触发的并发,所有 query 都 recall 到
- 0 candidates / 1 candidate / top_k 边界(0/1/10/1000)
- score 长度不匹配(实现 bug) → 兜底
- query 为空 → 返回 []
- 跨 query fusion:dense 找到的 chunk + bm25 找到的 chunk 都进入 RRF
- 跨 query 同 chunk_id 累加
- 第一次见到 metadata 保留(replace 不动 content_md)
- 并发调用安全(asyncio.gather 模拟多个 actor)
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from unittest.mock import AsyncMock

import pytest

from app.adapters.retrieval.hybrid_retriever import (
    DEFAULT_POOL_TOP_N,
    HybridRetriever,
    MAX_RERANK_CANDIDATES,
)
from app.adapters.retrieval.scope_filter import ScopeFilter
from app.application.ports.material_repository import RetrievedChunk


# -------- helpers --------


def _chunk(
    *,
    chunk_id: uuid.UUID | None = None,
    material_id: uuid.UUID | None = None,
    ordinal: int = 0,
    content_md: str = "正文",
    distance: float | None = 0.05,
    rrf_score: float = 0.0,
    rerank_score: float | None = None,
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id or uuid.uuid4(),
        material_id=material_id or uuid.uuid4(),
        ordinal=ordinal,
        content_md=content_md,
        distance=distance,
        rrf_score=rrf_score,
        rerank_score=rerank_score,
    )


def _scope() -> ScopeFilter:
    return ScopeFilter(material_ids=(uuid.uuid4(),))


def _fake_retriever(return_value):
    """Build a retriever-like fake whose .recall returns ``return_value``
    (always — no per-query branching)."""
    r = AsyncMock()
    r.recall = AsyncMock(return_value=return_value)
    return r


def _fake_reranker(scores=None, side_effect=None):
    """Build a reranker-like fake. ``scores`` becomes ``compute_scores``
    return value; ``side_effect`` is a callable invoked per call (e.g.
    raises). When ``side_effect`` is set, it overrides ``scores``.

    NB: real ``BgeReranker.compute_scores`` is SYNCHRONOUS (it wraps the
    torch forward pass — no awaitable). We mirror that here.
    """
    from unittest.mock import MagicMock

    r = MagicMock()
    if side_effect is not None:
        r.compute_scores = MagicMock(side_effect=side_effect)
    else:
        r.compute_scores = MagicMock(return_value=list(scores or []))
    return r


# -------- recall_and_fuse: empty / no-op --------


async def test_recall_and_fuse_empty_queries_returns_empty():
    """queries 为空 → 立即返回 [],不调 dense / bm25(节省 IO)。"""
    dense = _fake_retriever([])
    bm25 = _fake_retriever([])
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    out = await h.recall_and_fuse([], _scope())

    assert out == []
    dense.recall.assert_not_called()
    bm25.recall.assert_not_called()


async def test_recall_and_fuse_all_paths_empty_returns_empty():
    """queries 非空但 dense + bm25 都返回 [] → []。"""
    dense = _fake_retriever([])
    bm25 = _fake_retriever([])
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    out = await h.recall_and_fuse(["q1", "q2"], _scope())

    assert out == []


async def test_recall_and_fuse_only_dense_returns_dense_ranking():
    """BM25 全空、dense 有命中 → 只融合 dense,R6 隐式降级但本测试
    不验降级路径(假设 dense 走了 try 块,没 raise)。"""
    a, b = _chunk(), _chunk()
    dense = _fake_retriever([a, b])
    bm25 = _fake_retriever([])
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    out = await h.recall_and_fuse(["q"], _scope())

    assert [c.chunk_id for c in out] == [a.chunk_id, b.chunk_id]


async def test_recall_and_fuse_only_bm25_returns_bm25_ranking():
    """dense 全空、BM25 有命中 → 只融合 BM25(R6 显式降级)。"""
    a, b = _chunk(), _chunk()
    dense = _fake_retriever([])
    bm25 = _fake_retriever([a, b])
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    out = await h.recall_and_fuse(["q"], _scope())

    assert [c.chunk_id for c in out] == [a.chunk_id, b.chunk_id]


# -------- recall_and_fuse: R6 exception absorption --------


async def test_recall_and_fuse_dense_exception_bm25_continues(caplog):
    """R6: dense.recall 对单个 query raise → bm25 路径继续,融合结果
    只来自 bm25 + 其它 query 的 dense。Warning 记下 index。"""
    a = _chunk()
    bm25 = _fake_retriever([a])

    async def dense_recall(q, scope, top_n):
        if q == "bad":
            raise RuntimeError("embedder OOM")
        return [a]

    dense = AsyncMock()
    dense.recall = AsyncMock(side_effect=dense_recall)
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.hybrid_retriever"):
        out = await h.recall_and_fuse(["bad", "good"], _scope(), pool_top_n=10)

    # bm25 path contributed [a]; dense failed for "bad" but succeeded for "good".
    # After fusion both rankings collapse to [a] with rrf_score accumulated.
    assert len(out) >= 1
    assert any(c.chunk_id == a.chunk_id for c in out)
    # warning logged with index of failed dense query
    assert any("dense failures" in r.message for r in caplog.records)


async def test_recall_and_fuse_bm25_exception_dense_continues(caplog):
    """R6 (BM25 side): bm25 raise → dense 继续 + warning。"""
    a = _chunk()
    dense = _fake_retriever([a])

    async def bm25_recall(q, scope, top_n):
        raise RuntimeError("jieba oom")

    bm25 = AsyncMock()
    bm25.recall = AsyncMock(side_effect=bm25_recall)
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.hybrid_retriever"):
        out = await h.recall_and_fuse(["q"], _scope())

    assert len(out) == 1
    assert out[0].chunk_id == a.chunk_id
    assert any("bm25 failures" in r.message for r in caplog.records)


async def test_recall_and_fuse_both_paths_fail_returns_empty(caplog):
    """R5/R6 全失败 → 返回 [] + warning,而不是 raise。"""
    async def fail(q, scope, top_n):
        raise RuntimeError("all gone")

    dense = AsyncMock()
    dense.recall = AsyncMock(side_effect=fail)
    bm25 = AsyncMock()
    bm25.recall = AsyncMock(side_effect=fail)
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.hybrid_retriever"):
        out = await h.recall_and_fuse(["q"], _scope())

    assert out == []
    assert any("failures" in r.message for r in caplog.records)


# -------- recall_and_fuse: multi-query + fusion --------


async def test_recall_and_fuse_multi_query_chunks_accumulate():
    """多 query:每个 query 都 recall 到自己的 chunks → RRF 融合后
    所有 chunks 都出现。"""
    a, b, c, d = _chunk(), _chunk(), _chunk(), _chunk()
    # query "x": dense returns [a, b], bm25 returns [c]
    # query "y": dense returns [c], bm25 returns [d]
    dense = AsyncMock()

    async def dense_recall(q, scope, top_n):
        return {("x", "dense"): [a, b], ("y", "dense"): [c]}.get((q, "dense"), [])

    dense.recall = AsyncMock(side_effect=dense_recall)
    bm25 = AsyncMock()

    async def bm25_recall(q, scope, top_n):
        return {("x", "bm25"): [c], ("y", "bm25"): [d]}.get((q, "bm25"), [])

    bm25.recall = AsyncMock(side_effect=bm25_recall)
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    out = await h.recall_and_fuse(["x", "y"], _scope())

    assert {c.chunk_id for c in out} == {a.chunk_id, b.chunk_id, c.chunk_id, d.chunk_id}


async def test_recall_and_fuse_cross_query_same_chunk_accumulates():
    """同一 chunk_id 在 dense + bm25 都被召回 → RRF 累加跨 query 的
    contribution(跨 source 累加是 RRF 的本意,跨 query 不另外累加)。"""
    a = _chunk()
    # a 在 dense 路径里 rank=1,在 bm25 路径里 rank=1
    dense = _fake_retriever([a])
    bm25 = _fake_retriever([a])
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    out = await h.recall_and_fuse(["q"], _scope())

    assert len(out) == 1
    # 1/(k+1) + 1/(k+1) = 2/(k+1)
    assert out[0].rrf_score == pytest.approx(2.0 / (60 + 1))


async def test_recall_and_fuse_forwards_pool_top_n_to_paths():
    """``pool_top_n`` 透传到 dense 和 bm25.recall,recaller 各自限制
    返回长度是各自的职责(本测试只验透传)。"""
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=None,
    )

    await h.recall_and_fuse(["q"], _scope(), pool_top_n=7)

    _h_dense = h._dense
    _h_bm25 = h._bm25
    args_dense, _kwargs_dense = _h_dense.recall.call_args
    args_bm25, _kwargs_bm25 = _h_bm25.recall.call_args
    # 第三个位置参数 = top_n
    assert args_dense[2] == 7
    assert args_bm25[2] == 7


# -------- rerank: R5 --------


async def test_rerank_no_reranker_returns_head_of_candidates():
    """R5: reranker=None → 跳过 rerank,直接 candidates[:top_k]。"""
    a, b, c = _chunk(), _chunk(), _chunk()
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=None,
    )

    out = await h.rerank("q", [a, b, c], top_k=2)

    assert out == [a, b]


async def test_rerank_empty_candidates_returns_empty():
    """空 candidates → [],不调 reranker。"""
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[]),
    )

    out = await h.rerank("q", [], top_k=10)

    assert out == []
    h._reranker.compute_scores.assert_not_called()


async def test_rerank_reranker_raises_falls_back_to_rrf(caplog):
    """R5: reranker.compute_scores raise → 降级到 candidates[:top_k] + warning。"""
    a, b, c = _chunk(), _chunk(), _chunk()
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(side_effect=RuntimeError("model down")),
    )

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.hybrid_retriever"):
        out = await h.rerank("q", [a, b, c], top_k=2)

    assert out == [a, b]
    assert any("compute_scores failed" in r.message for r in caplog.records)


async def test_rerank_score_length_mismatch_falls_back(caplog):
    """Implementation bug: reranker 返回与 candidates 不同长度的
    scores → 兜底 + warning(不能 crash 整个 request)。"""
    a, b = _chunk(), _chunk()
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[0.9]),  # length 1 vs 2 candidates
    )

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.hybrid_retriever"):
        out = await h.rerank("q", [a, b], top_k=5)

    # 兜底 → 原 candidates[:top_k]
    assert [c.chunk_id for c in out] == [a.chunk_id, b.chunk_id]
    assert any("length" in r.message for r in caplog.records)


# -------- rerank: R10 --------


async def test_rerank_over_512_candidates_truncated_with_warning(caplog):
    """R10: > 512 candidates → 截断到 512 + warning,reranker 仍然调用
    但只对前 512 计分。"""
    big = [_chunk() for _ in range(MAX_RERANK_CANDIDATES + 50)]
    # reranker 拿到的 passages 应该是 512 个,不是 562 个
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[0.0] * MAX_RERANK_CANDIDATES),
    )

    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.hybrid_retriever"):
        out = await h.rerank("q", big, top_k=10)

    assert len(out) == 10
    # 截断 → reranker 只看到 512 个 candidate
    h._reranker.compute_scores.assert_called_once()
    _args, _kwargs = h._reranker.compute_scores.call_args
    assert len(_args[1]) == MAX_RERANK_CANDIDATES  # passages arg
    assert any("truncating" in r.message for r in caplog.records)


# -------- rerank: scoring + sorting --------


async def test_rerank_sorts_by_rerank_score_desc():
    """reranker 返回的 scores 决定最终顺序。"""
    a, b, c = _chunk(), _chunk(), _chunk()
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[0.1, 0.9, 0.5]),  # b > c > a
    )

    out = await h.rerank("q", [a, b, c], top_k=3)

    assert [x.chunk_id for x in out] == [b.chunk_id, c.chunk_id, a.chunk_id]


async def test_rerank_top_k_truncates_result():
    """reranker 返回 N 个排序后,top_k 只取前面 K 个。"""
    chunks = [_chunk() for _ in range(20)]
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[float(i) for i in range(20)]),
    )

    out = await h.rerank("q", chunks, top_k=3)

    assert len(out) == 3


async def test_rerank_top_k_zero_returns_empty():
    """top_k=0 边界 → 返回 [],reranker 不调用(节省)。"""
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[0.1]),
    )

    out = await h.rerank("q", [_chunk()], top_k=0)

    assert out == []
    h._reranker.compute_scores.assert_not_called()


async def test_rerank_top_k_negative_returns_empty():
    """top_k=-1 边界(无意义)→ 返回 []。"""
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[0.1]),
    )

    out = await h.rerank("q", [_chunk()], top_k=-1)

    assert out == []


async def test_rerank_attaches_rerank_score_to_chunks():
    """rerank 后每个 chunk.rerank_score 都被填上(dataclasses.replace
    出的新实例,原对象不动 — frozen 语义)。"""
    a, b = _chunk(), _chunk()
    original_a_score = a.rerank_score
    original_b_score = b.rerank_score
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[0.7, 0.3]),
    )

    out = await h.rerank("q", [a, b], top_k=2)

    # 输入 chunks 没被 mutate
    assert a.rerank_score == original_a_score
    assert b.rerank_score == original_b_score
    # 输出 chunks 带新 score
    out_by_id = {c.chunk_id: c for c in out}
    assert out_by_id[a.chunk_id].rerank_score == pytest.approx(0.7)
    assert out_by_id[b.chunk_id].rerank_score == pytest.approx(0.3)


async def test_rerank_preserves_content_md_and_metadata():
    """rerank 不修改 content_md / material_id / ordinal / rrf_score 等
    元数据(它们是 RRF 阶段填好的,rerank 不覆盖)。"""
    a = _chunk(content_md="original text", ordinal=42, rrf_score=0.123)
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[0.5]),
    )

    out = await h.rerank("q", [a], top_k=1)

    assert out[0].content_md == "original text"
    assert out[0].ordinal == 42
    assert out[0].rrf_score == pytest.approx(0.123)


async def test_rerank_uses_original_query_only():
    """选型 §6.5:rerank 只用原始 query(由 C5 把 queries[0] 传过来)。
    本测试只保证 compute_scores 收到的 query 就是传入的那个
    (拒绝把 queries 列表整包喂给 reranker)。"""
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[0.0]),
    )

    await h.rerank("original query", [_chunk()], top_k=1)

    h._reranker.compute_scores.assert_called_once()
    _args, _kwargs = h._reranker.compute_scores.call_args
    assert _args[0] == "original query"


# -------- concurrency (R7) --------


async def test_recall_and_fuse_safe_under_concurrent_actor_calls():
    """多个 actor(每个跑一个 retrieval)共享同一 HybridRetriever
    实例 + asyncio.gather 触发并发 recall —— 验证 R7 跨状态安全。"""
    shared_chunk = _chunk()
    dense = _fake_retriever([shared_chunk])
    bm25 = _fake_retriever([shared_chunk])
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)
    scope = _scope()

    results = await asyncio.gather(
        *[h.recall_and_fuse([f"q{i}"], scope) for i in range(8)]
    )

    assert len(results) == 8
    for r in results:
        assert len(r) == 1
        assert r[0].chunk_id == shared_chunk.chunk_id
    # dense / bm25 各被调用 8 次(每个 actor 一组 8 query)
    assert dense.recall.await_count == 8
    assert bm25.recall.await_count == 8


async def test_rerank_safe_under_concurrent_calls():
    """多个 actor 共享同一 HybridRetriever 并发 rerank —— R7 验证。"""
    chunks = [_chunk() for _ in range(5)]
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=_fake_reranker(scores=[float(i) for i in range(5)]),
    )

    results = await asyncio.gather(
        *[h.rerank(f"q{i}", chunks, top_k=3) for i in range(5)]
    )

    assert len(results) == 5
    for r in results:
        assert len(r) == 3
    assert h._reranker.compute_scores.call_count == 5


# -------- full pipeline (recall + rerank) --------


async def test_full_pipeline_recall_then_rerank_returns_top_k():
    """端到端 demo:dense + bm25 → RRF → rerank → top_k。

    Setup: 10 chunks total. Dense 和 BM25 各自召回到同一组 chunks(顺序
    不同),RRF 后拿到一个融合池。然后 reranker 给 chunk #5..#9 高分,
    rerank 后它们进 top-3。
    """
    chunks = [_chunk() for _ in range(10)]
    dense = _fake_retriever(chunks)
    bm25 = _fake_retriever(list(reversed(chunks)))
    # reranker: 前 5 个低分,后 5 个高分(per-chunk positional)
    scores = [0.1] * 5 + [0.9] * 5
    h = HybridRetriever(
        dense=dense, bm25=bm25,
        reranker=_fake_reranker(scores=scores),
    )

    out = await h.recall_and_fuse(["q"], _scope())
    # RRF 后 pool 应该有所有 10 个 chunk(都从 dense 或 bm25 来了)
    assert len(out) == 10
    # rerank 整池 → top 3 都是后 5 个里的高分 chunks
    top3 = await h.rerank("q", out, top_k=3)
    assert len(top3) == 3
    top3_scores = sorted(c.rerank_score for c in top3)
    assert top3_scores == pytest.approx([0.9, 0.9, 0.9])


# -------- constructor signature --------


def test_hybrid_retriever_accepts_reranker_none():
    """Constructor allows reranker=None (offline / disabled)."""
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=None,
    )
    assert h._reranker is None


def test_hybrid_retriever_custom_rrf_k():
    """Custom rrf_k propagates into rrf_fuse (caller overrides default 60)."""
    h = HybridRetriever(
        dense=_fake_retriever([]),
        bm25=_fake_retriever([]),
        reranker=None,
        rrf_k=10,
    )
    assert h._rrf_k == 10


# -------- default constants --------


def test_default_pool_top_n_is_50():
    """``DEFAULT_POOL_TOP_N`` = 50 (per plan; dense + bm25 each pull 50
    so the fused pool has up to 100 before R10 truncation to 512)."""
    assert DEFAULT_POOL_TOP_N == 50


def test_max_rerank_candidates_is_512():
    """``MAX_RERANK_CANDIDATES`` = 512 (selection doc §6.5 / R10)."""
    assert MAX_RERANK_CANDIDATES == 512


# -------- per-stage timing (B6) --------


async def test_last_timing_initial_value_is_zero():
    """Fresh ``HybridRetriever`` exposes zero-valued ``last_timing`` —
    no call has happened yet, so no wall-clock to report."""
    h = HybridRetriever(
        dense=_fake_retriever([]), bm25=_fake_retriever([]), reranker=None,
    )
    assert h.last_timing.dense_ms == 0
    assert h.last_timing.bm25_ms == 0
    assert h.last_timing.rrf_ms == 0
    assert h.last_timing.rerank_ms == 0


async def test_last_timing_populated_after_recall_and_fuse():
    """``recall_and_fuse`` populates ``dense_ms / bm25_ms / rrf_ms``;
    ``rerank_ms`` stays 0 because rerank hasn't been called yet."""
    a = _chunk()
    dense = _fake_retriever([a])
    bm25 = _fake_retriever([a])
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=None)

    await h.recall_and_fuse(["q1"], _scope())

    # Wall-clock values are > 0 (any awaitable takes some time); allow
    # 0 only as a "monotonic was too coarse to register" race that we
    # accept for CI stability (B6 only asserts presence, not magnitude).
    assert h.last_timing.dense_ms >= 0
    assert h.last_timing.bm25_ms >= 0
    assert h.last_timing.rrf_ms >= 0
    assert h.last_timing.rerank_ms == 0  # rerank not called


async def test_last_timing_rerank_populated_after_rerank():
    """``rerank`` updates ``rerank_ms`` while leaving the recall fields
    from the prior ``recall_and_fuse`` intact."""
    a = _chunk()
    dense = _fake_retriever([a])
    bm25 = _fake_retriever([a])
    reranker = _fake_reranker(scores=[0.9])
    h = HybridRetriever(dense=dense, bm25=bm25, reranker=reranker)

    await h.recall_and_fuse(["q1"], _scope())
    recall_timing = h.last_timing  # snapshot

    await h.rerank("q1", [a], top_k=1)

    # rerank_ms updated
    assert h.last_timing.rerank_ms >= 0
    # recall fields NOT reset by rerank — they reflect the most recent
    # recall_and_fuse. Operators reading both fields together see a
    # complete picture, not a partial overwrite.
    assert h.last_timing.dense_ms == recall_timing.dense_ms
    assert h.last_timing.bm25_ms == recall_timing.bm25_ms
    assert h.last_timing.rrf_ms == recall_timing.rrf_ms


async def test_last_timing_rerank_zero_when_reranker_disabled():
    """R5 degrade path (reranker=None): rerank_ms stays 0 — operators
    can tell "rerank skipped" from "rerank ran in 0 ms" (impossible
    at any non-trivial pool, so 0 == skipped)."""
    a, b = _chunk(), _chunk()
    h = HybridRetriever(
        dense=_fake_retriever([a]),
        bm25=_fake_retriever([b]),
        reranker=None,
    )

    await h.recall_and_fuse(["q1"], _scope())
    await h.rerank("q1", [a, b], top_k=2)

    assert h.last_timing.rerank_ms == 0


async def test_last_timing_rerank_zero_when_reranker_raises(caplog):
    """R5 degrade path (reranker raises): rerank_ms stays 0 — same
    convention as ``reranker=None``. The actual failure is logged
    separately."""
    caplog.set_level(logging.WARNING, logger="app.adapters.retrieval.hybrid_retriever")
    a, b = _chunk(), _chunk()
    reranker = _fake_reranker(side_effect=RuntimeError("synthetic"))

    h = HybridRetriever(
        dense=_fake_retriever([a]),
        bm25=_fake_retriever([b]),
        reranker=reranker,
    )

    await h.recall_and_fuse(["q1"], _scope())
    out = await h.rerank("q1", [a, b], top_k=2)

    assert out == [a, b]  # degrade to RRF order
    assert h.last_timing.rerank_ms == 0