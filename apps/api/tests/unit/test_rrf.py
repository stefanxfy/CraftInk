"""Unit tests for ``rrf_fuse`` (Phase C / C3).

Covers the 反例 matrix:
- 空输入 ``[]`` → ``[]``
- 单源 → 等价于源排序(RRF with one source is just 1/(k+rank))
- 双源 rank 冲突(同 chunk 在两路不同 rank)→ 累加
- 重复 chunk(同 id 在同 ranking 多次)→ 只算一次
- k=0 / k=-1 边界(不合法 raise)
- 单 ranking 内多个 chunks、跨 ranking 多 chunks 顺序
- 排序稳定性(等分 chunks 保留插入序)
- 默认 k = 60 的语义
- 超大 ranking 截断(_MAX_RANKING_LEN 兜底)
- dataclasses.replace 不污染原对象(frozen 语义)
- msgpack 兼容性 — 加字段后,旧构造方式仍 work

``rrf_fuse`` 是纯函数,无 IO、无副作用,所有测试同步跑(非 async)。
"""
from __future__ import annotations

import dataclasses
import logging
import uuid

import pytest

from app.adapters.retrieval.rrf import DEFAULT_K, rrf_fuse
from app.application.ports.material_repository import RetrievedChunk


# -------- helpers --------


def _chunk(
    *,
    chunk_id: uuid.UUID | None = None,
    material_id: uuid.UUID | None = None,
    ordinal: int = 0,
    content_md: str = "正文",
    rrf_score: float = 0.0,
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id or uuid.uuid4(),
        material_id=material_id or uuid.uuid4(),
        ordinal=ordinal,
        content_md=content_md,
        distance=0.05,
        rrf_score=rrf_score,
    )


# -------- empty / no-op cases --------


def test_fuse_empty_rankings_returns_empty():
    """空输入 ``[]`` → ``[]``(no rankings at all = no chunks)。"""
    assert rrf_fuse([]) == []


def test_fuse_only_empty_inner_rankings_returns_empty():
    """``[[], [], []]`` 全空 ranking → ``[]``(每个 source 都 0 hit)。"""
    assert rrf_fuse([[], [], []]) == []


def test_fuse_mixed_empty_and_non_empty_drops_empty_sources():
    """Empty inner rankings are silently skipped; non-empty sources
    contribute normally. No synthetic chunks are produced for the empties."""
    a, b = _chunk(), _chunk()
    out = rrf_fuse([[], [a, b], []])
    assert [c.chunk_id for c in out] == [a.chunk_id, b.chunk_id]


# -------- single-source: 1/(k+rank) --------


def test_single_source_matches_1_over_k_plus_rank():
    """单源 RRF 等价于 1/(k+rank) 按原序输出(rrf_score 字段填好)。"""
    a, b, c = _chunk(), _chunk(), _chunk()
    out = rrf_fuse([[a, b, c]])
    assert [x.chunk_id for x in out] == [a.chunk_id, b.chunk_id, c.chunk_id]
    assert out[0].rrf_score == pytest.approx(1.0 / (DEFAULT_K + 1))
    assert out[1].rrf_score == pytest.approx(1.0 / (DEFAULT_K + 2))
    assert out[2].rrf_score == pytest.approx(1.0 / (DEFAULT_K + 3))


# -------- two-source accumulation --------


def test_two_source_accumulation_sums_contributions():
    """双源同 chunk 不同 rank → rrf_score = 1/(k+r1) + 1/(k+r2)。"""
    a, b = _chunk(), _chunk()
    out = rrf_fuse(
        [[a, b], [b, a]],  # dense ranks a>b; bm25 ranks b>a
    )
    by_id = {c.chunk_id: c for c in out}
    # a: rank 1 in dense + rank 2 in bm25
    assert by_id[a.chunk_id].rrf_score == pytest.approx(
        1.0 / (DEFAULT_K + 1) + 1.0 / (DEFAULT_K + 2)
    )
    # b: rank 2 in dense + rank 1 in bm25 → same score as a
    assert by_id[b.chunk_id].rrf_score == pytest.approx(
        1.0 / (DEFAULT_K + 2) + 1.0 / (DEFAULT_K + 1)
    )


def test_two_source_disjoint_chunks_both_present():
    """两个 ranking chunks 完全不相交 → 全部出现,按各自 1/(k+rank)
    排序(等价于单源两次)。"""
    a, b, c, d = _chunk(), _chunk(), _chunk(), _chunk()
    out = rrf_fuse([[a, b], [c, d]])
    assert {c.chunk_id for c in out} == {a.chunk_id, b.chunk_id, c.chunk_id, d.chunk_id}
    # a and c tied at 1/(k+1); b and d tied at 1/(k+2). Stable sort keeps
    # dense-then-bm25 iteration order within ties.
    scores = [(c.chunk_id, c.rrf_score) for c in out]
    assert scores[0][1] == pytest.approx(1.0 / (DEFAULT_K + 1))
    assert scores[1][1] == pytest.approx(1.0 / (DEFAULT_K + 1))
    assert scores[2][1] == pytest.approx(1.0 / (DEFAULT_K + 2))
    assert scores[3][1] == pytest.approx(1.0 / (DEFAULT_K + 2))


def test_three_source_uses_all_contributions():
    """三源(模拟未来加 sparse / cross-encoder):同 chunk 累加三次。"""
    a, b = _chunk(), _chunk()
    out = rrf_fuse(
        [[a, b], [a, b], [b, a]],
    )
    by_id = {c.chunk_id: c for c in out}
    # a: dense=1, bm25=1, sparse=2 → 1/(k+1) + 1/(k+1) + 1/(k+2)
    assert by_id[a.chunk_id].rrf_score == pytest.approx(
        2.0 / (DEFAULT_K + 1) + 1.0 / (DEFAULT_K + 2)
    )
    # b: dense=2, bm25=2, sparse=1 → 1/(k+2) + 1/(k+2) + 1/(k+1)
    assert by_id[b.chunk_id].rrf_score == pytest.approx(
        2.0 / (DEFAULT_K + 2) + 1.0 / (DEFAULT_K + 1)
    )


# -------- duplicates within a single ranking --------


def test_duplicate_chunk_in_same_ranking_counted_once():
    """同一 ranking 内出现两次的 chunk 只算一次(取首次出现 = 最佳 rank)。"""
    a, b = _chunk(), _chunk()
    a_dup = dataclasses.replace(a, content_md="dup")
    # a at rank 1 AND rank 3 in the same ranking — credit only rank 1.
    out = rrf_fuse([[a, b, a_dup]])
    by_id = {c.chunk_id: c for c in out}
    assert len(out) == 2
    # rrf_score is 1/(k+1), NOT 1/(k+1) + 1/(k+3)
    assert by_id[a.chunk_id].rrf_score == pytest.approx(1.0 / (DEFAULT_K + 1))
    assert by_id[b.chunk_id].rrf_score == pytest.approx(1.0 / (DEFAULT_K + 2))


def test_duplicate_in_one_source_but_not_other_counts_each():
    """Chunk 在 ranking A 重复、在 ranking B 单次 → A 算一次,B 算一次
    (跨 ranking 累加是 RRF 的本意)。"""
    a, b = _chunk(), _chunk()
    a_dup = dataclasses.replace(a, content_md="dup-in-source-1")
    out = rrf_fuse([[a, b, a_dup], [a, b]])
    by_id = {c.chunk_id: c for c in out}
    # a: source 1 rank 1 (deduped) + source 2 rank 1
    assert by_id[a.chunk_id].rrf_score == pytest.approx(
        1.0 / (DEFAULT_K + 1) + 1.0 / (DEFAULT_K + 1)
    )


def test_first_seen_chunk_wins_metadata():
    """同一 chunk_id 在两个 source 都出现 → ``content_md`` / ``distance``
    等 metadata 取首次见到的实例(dense 通常先于 bm25 跑)。"""
    a_real = _chunk(content_md="dense-says-this")
    a_bm25 = dataclasses.replace(a_real, content_md="bm25-says-this", distance=None)
    out = rrf_fuse([[a_real], [a_bm25]])
    assert len(out) == 1
    assert out[0].content_md == "dense-says-this"


# -------- k boundary --------


def test_k_zero_raises():
    """k=0 → rank=1 时 1/(0+1)=1 是合法的,但 rank→∞ 时 1/0 undefined;
    按 plan §C3 反例矩阵: k=0 是不合法 raise。"""
    with pytest.raises(ValueError, match="k must be positive"):
        rrf_fuse([[_chunk()]], k=0)


def test_k_negative_raises():
    """k<0 → 1/(k+rank) 在大 rank 时会反向求值,无意义。"""
    with pytest.raises(ValueError, match="k must be positive"):
        rrf_fuse([[_chunk()]], k=-1)


def test_custom_k_propagates_to_score():
    """Custom k flows through to the score (sanity check that the
    default isn't hard-coded)."""
    a = _chunk()
    out = rrf_fuse([[a]], k=10)
    assert out[0].rrf_score == pytest.approx(1.0 / 11)


# -------- input safety --------


def test_fuse_ranking_with_one_chunk():
    """Single chunk in a single source → that chunk with its rrf_score。"""
    a = _chunk()
    out = rrf_fuse([[a]])
    assert [c.chunk_id for c in out] == [a.chunk_id]
    assert out[0].rrf_score == pytest.approx(1.0 / (DEFAULT_K + 1))


def test_fuse_ranking_with_no_chunks_returns_empty():
    """一个 ranking 但空 → 与单 ranking 单空 source 一致。"""
    assert rrf_fuse([[]]) == []


# -------- sort stability --------


def test_tied_scores_preserve_first_seen_order():
    """等分 chunks 保留首次见到的顺序(dense 先于 bm25 提交时,
    dense 内的相对序稳定保留)→ 让 C4 的 dense-then-bm25 调用约定
    与 stable sort 协同。"""
    a, b = _chunk(), _chunk()
    # Both rankings have a at rank 1, b at rank 2 → tied scores.
    # Dense is iterated first → a should appear before b in the output.
    out = rrf_fuse([[a, b], [a, b]])
    assert [c.chunk_id for c in out] == [a.chunk_id, b.chunk_id]


# -------- frozen-dataclass + replace semantics --------


def test_fuse_does_not_mutate_input_chunks():
    """``rrf_fuse`` is pure: 输入 chunk 的 rrf_score 仍是 0.0(不 mutate)。
    Output 是 dataclasses.replace 出来的 *新* frozen 实例。"""
    a = _chunk()
    original_score = a.rrf_score
    out = rrf_fuse([[a]])
    # input untouched
    assert a.rrf_score == original_score
    # output is a different object
    assert out[0] is not a
    # output has the new score
    assert out[0].rrf_score != original_score


def test_fuse_preserves_bm25_score_on_dual_source_chunks():
    """双源都命中同一 chunk 时,cannonical 由 dense 端先写入(distance 有值,
    bm25_score=None)。BM25 端后写入时,必须把 bm25_score 通过 dataclasses.replace
    补到 canonical 上 —— 否则下游 `_summarise_stats` 用 `bm25_score is not None`
    计数 BM25 参与时,会全部漏算 → bm25_recall_count 静默 0
    (fail-soft lie, 同 [[rerank-silent-degrade]])。
    反向对称:dense 后到时,distance 应被补到 canonical 上。"""
    cid = uuid.uuid4()
    # dense chunk: 有 distance, 没 bm25_score
    dense_chunk = dataclasses.replace(_chunk(), chunk_id=cid, distance=0.3)
    # bm25 chunk: 没 distance(_chunk 默认 0.05,我们显式置 None),有 bm25_score
    bm25_chunk = dataclasses.replace(
        _chunk(), chunk_id=cid, distance=None, bm25_score=8.7,
    )

    out = rrf_fuse([[dense_chunk], [bm25_chunk]])
    assert len(out) == 1
    fused = out[0]
    # 两侧元数据都保留
    assert fused.distance == pytest.approx(0.3)
    assert fused.bm25_score == pytest.approx(8.7)
    # score = 1/(k+1) + 1/(k+1) (rank 1 in both)
    assert fused.rrf_score == pytest.approx(2.0 / (DEFAULT_K + 1))


def test_fuse_propagates_distance_when_bm25_came_first():
    """反向:cannonical 由 BM25 端先写入(无 distance),dense 后到时也补 distance。
    实际代码路径中 dense 总在前,但契约对称更稳。"""
    cid = uuid.uuid4()
    bm25_chunk = dataclasses.replace(
        _chunk(), chunk_id=cid, distance=None, bm25_score=3.0,
    )
    dense_chunk = dataclasses.replace(_chunk(), chunk_id=cid, distance=0.5)

    out = rrf_fuse([[bm25_chunk], [dense_chunk]])
    fused = out[0]
    assert fused.bm25_score == pytest.approx(3.0)
    assert fused.distance == pytest.approx(0.5)


def test_fuse_preserves_unrelated_metadata():
    """rrf_fuse 不应该 strip 任何字段(content_md / material_id / ordinal /
    distance / bm25_score / rerank_score 都原样保留)。"""
    a = _chunk(content_md="specific text", ordinal=42)
    a_with_scores = dataclasses.replace(a, bm25_score=12.5, rerank_score=0.9)
    out = rrf_fuse([[a_with_scores]])
    assert out[0].content_md == "specific text"
    assert out[0].ordinal == 42
    assert out[0].bm25_score == 12.5
    assert out[0].rerank_score == 0.9
    assert out[0].rrf_score == pytest.approx(1.0 / (DEFAULT_K + 1))


# -------- msgpack backward compat (RetrievedChunk shape change) --------


def test_retrieved_chunk_constructible_without_new_score_fields():
    """加 rrf_score / bm25_score / rerank_score 字段后,旧调用点
    (knowledge_repository 等) 用位置参数构造仍 work — 防止
    msgpack 反序列化或新代码漏字段时崩溃。"""
    c = RetrievedChunk(
        chunk_id=uuid.uuid4(),
        material_id=uuid.uuid4(),
        ordinal=1,
        content_md="x",
        distance=0.1,
        # 不传 bm25_score / rrf_score / rerank_score
    )
    assert c.bm25_score is None
    assert c.rrf_score == 0.0
    assert c.rerank_score is None


def test_retrieved_chunk_constructible_without_distance():
    """keyword-only path: distance 可省(None default)。"""
    c = RetrievedChunk(
        chunk_id=uuid.uuid4(),
        material_id=uuid.uuid4(),
        ordinal=1,
        content_md="x",
    )
    assert c.distance is None
    assert c.bm25_score is None


# -------- oversized ranking defensive truncation --------


def test_oversized_ranking_is_truncated_with_warning(caplog):
    """单 ranking 长度超过 ``_MAX_RANKING_LEN=4096`` 兜底 → 截断 + 记
    warning,不 raise(让上层 C4 继续工作,运维看日志)。"""
    from app.adapters.retrieval import rrf as _rrf

    cap = _rrf._MAX_RANKING_LEN
    huge = [_chunk() for _ in range(cap + 100)]
    with caplog.at_level(logging.WARNING, logger="app.adapters.retrieval.rrf"):
        out = rrf_fuse([[*huge]])
    # 截断到 MAX,so 输出里只有 4096 个 chunk。
    assert len(out) == cap
    assert any("truncating" in r.message for r in caplog.records)