"""Unit tests for ``seed_retrieve`` — the full-fetch KB seeder.

Covers the refactor that replaced topic-query vector retrieval with a
verbatim full-fetch of every chunk across the task's selected materials
(user decision: 全取 + 不截断 + 统一, see
``.claude/plans/golden-coalescing-dragonfly.md``).

We mock at the ``MaterialRepositoryImpl.get_chunks`` boundary — the seam
``seed_retrieve`` actually depends on. No vector retrieval is involved anymore,
so we never touch the embedder / pgvector path.
"""
from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.adapters.persistence.knowledge_repository import MaterialRepositoryImpl
from app.domain.knowledge.material import MaterialChunk
from app.infrastructure.langgraph.nodes._state import (
    K_FULL_INJECT,
    K_MESSAGES,
    K_SELECTED_MATERIAL_IDS,
    K_TOPIC,
    K_USE_KNOWLEDGE_BASE,
    NodeContext,
)
from app.infrastructure.langgraph.nodes.generate_draft import seed_retrieve


# -------- helpers --------


def _chunk(material_id: uuid.UUID, ordinal: int, content: str) -> MaterialChunk:
    return MaterialChunk(material_id=material_id, ordinal=ordinal, content_md=content)


def _patch_get_chunks(
    monkeypatch: pytest.MonkeyPatch,
    pages_by_material: dict[uuid.UUID, list[list[MaterialChunk]]],
) -> list[tuple[uuid.UUID, int, int]]:
    """Replace ``MaterialRepositoryImpl.get_chunks`` with a scripted fake.

    ``pages_by_material`` maps each material_id to its ordered list of pages
    (each page is a list of chunks). The fake honours ``limit``/``offset``
    exactly like the real repo's pagination so we can assert on roundtrips.
    Returns a list recording every ``(material_id, limit, offset)`` call.
    """
    calls: list[tuple[uuid.UUID, int, int]] = []

    async def fake(self, material_id, limit=500, offset=0):  # noqa: ARG001
        calls.append((material_id, limit, offset))
        pages = pages_by_material.get(material_id, [])
        idx = offset // limit if limit else 0
        return list(pages[idx]) if idx < len(pages) else []

    monkeypatch.setattr(MaterialRepositoryImpl, "get_chunks", fake)
    return calls


@pytest.fixture
def ctx() -> NodeContext:
    """A NodeContext whose session is never really hit (get_chunks is mocked)."""
    return NodeContext(session=MagicMock(), provider=MagicMock())


async def _run(state: dict[str, Any], ctx: NodeContext) -> str:
    """Run seed_retrieve and return the single HumanMessage's content."""
    result = await seed_retrieve(state, ctx=ctx)
    msgs = result[K_MESSAGES]
    assert len(msgs) == 1
    return msgs[0].content


# -------- tests --------


async def test_pulls_all_chunks_for_single_material(ctx, monkeypatch):
    """Single material with 3 chunks → all 3 rendered verbatim."""
    mid = uuid.uuid4()
    chunks = [
        _chunk(mid, 0, "段落零"),
        _chunk(mid, 1, "段落一"),
        _chunk(mid, 2, "段落二"),
    ]
    calls = _patch_get_chunks(monkeypatch, {mid: [chunks]})

    content = await _run(
        {K_TOPIC: "测试主题", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [mid]},
        ctx,
    )

    assert "段落零" in content and "段落一" in content and "段落二" in content
    # single page of 3 (< page_size) → exactly one roundtrip, no offset advance
    assert calls == [(mid, 500, 0)]


async def test_paginates_when_chunks_exceed_page_size(ctx, monkeypatch):
    """A material with 700 chunks (500 + 200 short page) → 2 paginated calls.

    The loop breaks as soon as a page comes back smaller than the page size
    (mirrors styles.py:351-361), so a 500+200 split only costs 2 roundtrips,
    not 3 — there's no need to probe for an empty third page.
    """
    mid = uuid.uuid4()
    page0 = [_chunk(mid, i, f"c{i}") for i in range(500)]
    page1 = [_chunk(mid, i, f"c{i}") for i in range(500, 700)]
    calls = _patch_get_chunks(monkeypatch, {mid: [page0, page1]})

    content = await _run(
        {K_TOPIC: "t", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [mid]},
        ctx,
    )

    # offset advances only after a FULL page; the short page breaks the loop
    assert calls == [(mid, 500, 0), (mid, 500, 500)]
    # all 700 chunks present (no silent truncation at the 200 default limit)
    assert content.count("material_chunk_id=") == 700


async def test_multiple_materials_keeps_scope_order(ctx, monkeypatch):
    """Chunks of m1 all appear before m2's, following the selected list order."""
    m1, m2 = uuid.uuid4(), uuid.uuid4()
    _patch_get_chunks(
        monkeypatch,
        {
            m1: [[_chunk(m1, 0, "m1c0"), _chunk(m1, 1, "m1c1")]],
            m2: [[_chunk(m2, 0, "m2c0"), _chunk(m2, 1, "m2c1"), _chunk(m2, 2, "m2c2")]],
        },
    )

    content = await _run(
        {K_TOPIC: "t", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [m1, m2]},
        ctx,
    )

    assert content.index("m1c0") < content.index("m1c1") < content.index("m2c0")
    assert content.index("m2c0") < content.index("m2c2")


async def test_use_kb_false_returns_empty_context_note(ctx, monkeypatch):
    """use_knowledge_base=False → get_chunks never called; empty note emitted."""
    calls = _patch_get_chunks(monkeypatch, {})

    content = await _run(
        {K_TOPIC: "主题X", K_USE_KNOWLEDGE_BASE: False, K_SELECTED_MATERIAL_IDS: [uuid.uuid4()]},
        ctx,
    )

    assert calls == []
    assert "主题X" in content
    assert "无素材片段" in content


async def test_empty_scope_returns_empty_context_note(ctx, monkeypatch):
    """Empty selected_material_ids → degrade to empty note (strict scope, no
    whole-corpus fallback — intentional behaviour change)."""
    calls = _patch_get_chunks(monkeypatch, {})

    for selected in (None, []):
        content = await _run(
            {K_TOPIC: "主题Y", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: selected},
            ctx,
        )
        assert calls == []
        assert "无素材片段" in content


async def test_material_with_zero_chunks_returns_empty_context_note(ctx, monkeypatch):
    """A selected material whose get_chunks is always empty → degrade gracefully."""
    mid = uuid.uuid4()
    calls = _patch_get_chunks(monkeypatch, {mid: [[]]})

    content = await _run(
        {K_TOPIC: "t", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [mid]},
        ctx,
    )

    assert calls == [(mid, 500, 0)]  # probed once, got nothing, stopped
    assert "无素材片段" in content


async def test_human_message_carries_topic_and_chunks(ctx, monkeypatch):
    """Rendered content starts with the topic and carries the material_chunk_id
    marker so the model can reference which chunk informed each paragraph
    (article-level material tracking via ``selected_material_ids`` — phase 2
    removed per-paragraph citation fields, but the chunk-id marker stays as
    context for the LLM)."""
    mid = uuid.uuid4()
    c = _chunk(mid, 7, "正文片段")
    _patch_get_chunks(monkeypatch, {mid: [[c]]})

    content = await _run(
        {K_TOPIC: "我的主题", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [mid]},
        ctx,
    )

    assert content.startswith("<kb>\n")
    assert content.rstrip().endswith("</kb>")
    assert "主题：我的主题" in content
    assert f"material_chunk_id={c.id}" in content
    assert f"material={mid}" in content
    assert "ordinal=7" in content
    assert "正文片段" in content


async def test_no_truncation_in_rendered_content(ctx, monkeypatch):
    """A 5000-char chunk is rendered in full — no [:N] truncation (decision 2)."""
    mid = uuid.uuid4()
    big = "字" * 5000
    _patch_get_chunks(monkeypatch, {mid: [[_chunk(mid, 0, big)]]})

    content = await _run(
        {K_TOPIC: "t", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [mid]},
        ctx,
    )

    assert big in content
    assert content.count("字") == 5000


# -------- KB reference-material boundary (regression for 2026-07-22 18:01:47) --------


async def test_seed_retrieve_wraps_kb_in_tag_and_metadata(ctx, monkeypatch):
    """The KB HumanMessage must be wrapped in <kb>...</kb> and carry
    ``additional_kwargs={"source": "kb_reference", "is_instruction": False}``
    so the system prompt's "引用材料约定" rule has a structural target
    inside the conversation. This is the load-bearing change that
    addresses the 2026-07-22 18:01:47 ``DraftArticle`` ``content_md``
    dict-vs-str failure (KB code tokens bleeding into tool-call args)."""
    mid = uuid.uuid4()
    _patch_get_chunks(monkeypatch, {mid: [[_chunk(mid, 0, "正文片段")]]})

    result = await seed_retrieve(
        {K_TOPIC: "t", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [mid]},
        ctx=ctx,
    )
    msgs = result[K_MESSAGES]
    assert len(msgs) == 1
    msg = msgs[0]
    # The HumanMessage must carry the additional_kwargs metadata.
    assert msg.additional_kwargs.get("source") == "kb_reference"
    assert msg.additional_kwargs.get("is_instruction") is False
    # The content must be wrapped in <kb>...</kb> with the topic + chunk
    # material kept verbatim between the tags.
    assert msg.content.startswith("<kb>\n")
    assert msg.content.rstrip().endswith("</kb>")
    assert "主题：t" in msg.content
    assert "正文片段" in msg.content
    # And the </kb> close tag must close at the very end (no trailing junk).
    closing = msg.content.rfind("</kb>")
    assert closing == len(msg.content) - len("</kb>"), (
        "no content may appear after the </kb> close tag"
    )


async def test_seed_retrieve_kb_wrapping_preserves_chunk_verbatim(ctx, monkeypatch):
    """The <kb>...</kb> wrapping must NOT rewrite the inner KB content. Any
    < or > inside Markdown / code spans / table syntax must survive
    unchanged so we don't break legitimate Markdown that happens to
    contain those characters."""
    mid = uuid.uuid4()
    chunk_text = (
        "## 标题\n\n"
        "代码段：`a < b and c > d`\n\n"
        "比较：1 < 2 > 0\n\n"
        "```python\nif x < 10 and y > 0: pass\n```\n\n"
        "_SATISFIED_MARKER = \"<<NO_REVISIONS_NEEDED>>\"\n"
    )
    _patch_get_chunks(monkeypatch, {mid: [[_chunk(mid, 0, chunk_text)]]})

    result = await seed_retrieve(
        {K_TOPIC: "t", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [mid]},
        ctx=ctx,
    )
    msg = result[K_MESSAGES][0]
    # The chunk text is inside the <kb>...</kb> envelope, unchanged.
    assert chunk_text in msg.content
    # No sanitization of < or > (would corrupt legitimate Markdown).
    assert msg.content.count("`a < b and c > d`") == 1
    assert msg.content.count("if x < 10 and y > 0: pass") == 1
    assert msg.content.count("<<NO_REVISIONS_NEEDED>>") == 1


async def test_seed_retrieve_empty_kb_still_wrapped(ctx, monkeypatch):
    """Even when there's no KB content (use_kb=False / empty scope / zero
    chunks), the HumanMessage must still carry the <kb>...</kb> wrapping
    and additional_kwargs so the boundary rule is uniformly enforced."""
    _patch_get_chunks(monkeypatch, {})

    result = await seed_retrieve(
        {K_TOPIC: "t", K_USE_KNOWLEDGE_BASE: False, K_SELECTED_MATERIAL_IDS: []},
        ctx=ctx,
    )
    msg = result[K_MESSAGES][0]
    assert msg.additional_kwargs.get("source") == "kb_reference"
    assert msg.additional_kwargs.get("is_instruction") is False
    assert msg.content.startswith("<kb>\n")
    assert msg.content.rstrip().endswith("</kb>")
    assert "无素材片段" in msg.content


# -------- M7 overlap dedup (2026-08-04) --------


async def test_render_dedups_overlap_between_adjacent_chunks(ctx, monkeypatch):
    """Chunk N+1's head (== chunk N's tail, the M7 sentence overlap) is
    stripped so the full-joined seed corpus doesn't repeat the overlapping
    sentences. The overlap string is > 40 chars to clear the dedup floor."""
    mid = uuid.uuid4()
    overlap = "这是一段足够长的重叠句子内容专门用来触发去重逻辑的最小阈值要求超过四十个字符才能被识别。"
    chunks = [
        _chunk(mid, 0, f"开头内容甲。{overlap}"),
        _chunk(mid, 1, f"{overlap}接续的新内容乙。"),
    ]
    _patch_get_chunks(monkeypatch, {mid: [chunks]})

    content = await _run(
        {K_TOPIC: "t", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [mid]},
        ctx,
    )
    # The overlap sentence appears once (kept in chunk 0, stripped from chunk 1).
    assert content.count(overlap) == 1, "overlap leaked — rendered twice"
    # The new tail of chunk 1 survives the dedup.
    assert "接续的新内容乙。" in content


async def test_render_keeps_cross_material_prefix_verbatim(ctx, monkeypatch):
    """Different materials never overlap — even when two chunks share an
    identical >40-char prefix, both are kept verbatim (dedup is scoped to
    same-material consecutive ordinals only)."""
    m1, m2 = uuid.uuid4(), uuid.uuid4()
    shared = "一段共有的较长文本内容专门用来验证跨素材之间不会被错误去重的边界情况需超过四十字符阈值。"
    _patch_get_chunks(
        monkeypatch,
        {
            m1: [[_chunk(m1, 0, f"{shared}甲")]],
            m2: [[_chunk(m2, 0, f"{shared}乙")]],
        },
    )

    content = await _run(
        {K_TOPIC: "t", K_USE_KNOWLEDGE_BASE: True, K_SELECTED_MATERIAL_IDS: [m1, m2]},
        ctx,
    )
    # Cross-material → both copies kept (no false dedup).
    assert content.count(shared) == 2


# -------- Phase C / C6 — full_inject 分流 --------


async def test_full_inject_false_skips_full_fetch(ctx, monkeypatch):
    """full_inject=False → get_chunks is NEVER called (the runner will use
    HybridRetriever on demand). Only the topic is shipped as the seed."""
    mid = uuid.uuid4()
    calls = _patch_get_chunks(monkeypatch, {mid: [[_chunk(mid, 0, "正文片段")]]})

    content = await _run(
        {
            K_TOPIC: "R3 主题检索",
            K_USE_KNOWLEDGE_BASE: True,
            K_SELECTED_MATERIAL_IDS: [mid],
            K_FULL_INJECT: False,
        },
        ctx,
    )

    # The full fetch was skipped entirely.
    assert calls == []
    # The seed is topic-only (no <kb> wrapper, no chunk content).
    assert content == "主题：R3 主题检索"
    assert "<kb>" not in content
    assert "正文片段" not in content


async def test_full_inject_false_seed_carries_full_inject_marker(ctx, monkeypatch):
    """full_inject=False seed HumanMessage carries ``full_inject=False`` in
    additional_kwargs so observability / future audit hooks can spot it."""
    result = await seed_retrieve(
        {
            K_TOPIC: "t",
            K_USE_KNOWLEDGE_BASE: True,
            K_SELECTED_MATERIAL_IDS: [uuid.uuid4()],
            K_FULL_INJECT: False,
        },
        ctx=ctx,
    )
    msg = result[K_MESSAGES][0]
    assert msg.additional_kwargs.get("full_inject") is False
    assert msg.additional_kwargs.get("source") == "topic_seed"


async def test_full_inject_default_is_true_preserves_legacy_behavior(ctx, monkeypatch):
    """No ``K_FULL_INJECT`` in state → default True, full fetch runs
    (legacy behaviour preserved post-migration)."""
    mid = uuid.uuid4()
    calls = _patch_get_chunks(monkeypatch, {mid: [[_chunk(mid, 0, "正文片段")]]})

    state = {
        K_TOPIC: "t",
        K_USE_KNOWLEDGE_BASE: True,
        K_SELECTED_MATERIAL_IDS: [mid],
        # K_FULL_INJECT deliberately omitted
    }
    content = await _run(state, ctx)

    assert calls == [(mid, 500, 0)]  # full fetch happened
    assert "正文片段" in content
    assert "<kb>" in content


async def test_full_inject_false_with_empty_scope_emits_topic_seed(ctx, monkeypatch):
    """full_inject=False + empty selected_material_ids → topic-only seed
    (no error, no whole-corpus fallback — strict scope honoured)."""
    calls = _patch_get_chunks(monkeypatch, {})

    content = await _run(
        {
            K_TOPIC: "t",
            K_USE_KNOWLEDGE_BASE: True,
            K_SELECTED_MATERIAL_IDS: [],
            K_FULL_INJECT: False,
        },
        ctx,
    )

    assert calls == []
    assert content == "主题：t"


async def test_full_inject_false_with_use_kb_false_emits_topic_seed(ctx, monkeypatch):
    """full_inject=False AND use_kb=False → topic-only seed (KB disabled
    means nothing to inject regardless of mode)."""
    calls = _patch_get_chunks(monkeypatch, {})

    content = await _run(
        {
            K_TOPIC: "t",
            K_USE_KNOWLEDGE_BASE: False,
            K_SELECTED_MATERIAL_IDS: [uuid.uuid4()],
            K_FULL_INJECT: False,
        },
        ctx,
    )

    assert calls == []
    assert content == "主题：t"


async def test_full_inject_false_with_empty_topic_still_emits_seed(ctx, monkeypatch):
    """full_inject=False + empty topic → topic-only seed (empty topic
    still gets emitted as the seed turn)."""
    calls = _patch_get_chunks(monkeypatch, {})

    content = await _run(
        {
            K_TOPIC: "",
            K_USE_KNOWLEDGE_BASE: True,
            K_SELECTED_MATERIAL_IDS: [uuid.uuid4()],
            K_FULL_INJECT: False,
        },
        ctx,
    )

    # The pre-existing early-return on empty topic still applies — get_chunks
    # is NOT called for empty topic regardless of full_inject. The seed
    # emits the topic text (possibly empty).
    assert calls == []
