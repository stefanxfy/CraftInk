"""Unit tests for ``persist_article_version`` (SC-002 / 2026-07-24).

Exercises the independent-transaction contract: when the function returns,
``ArticleVersion`` + ``Paragraph`` rows are COMMITTED — visible to a
separate DB connection (or, equivalently, the API server's session pool).
Without this, the STAGE_COMPLETED WS event invalidates the frontend stages
query, the new ``StageTimeline`` mounts ``StageArticlePreview``, but
``useParagraphs`` calls ``GET /article-versions/{id}/paragraphs`` on a
different connection — which cannot see the paragraphs (still unflushed in
the graph's outer session) — and the draft body renders empty until a
manual page refresh. The "实时阶段进度 DRAFT 正文空,刷新后正常" bug.

Tests run against an in-memory SQLite engine wired into the module-level
``db_session._session_factory`` so the function-under-test's internal
``async with transaction()`` block lands on the test DB.
"""
from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapters.persistence.paragraph_repository import ParagraphRepositoryImpl
from app.adapters.persistence.task_repository import (
    ArticleTaskRepositoryImpl,
    TaskRunRepositoryImpl,
)
from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import TaskRun

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def db_setup():
    """Install an in-memory SQLite engine into ``db_session`` and create
    schema. Restores the original factory on teardown."""
    from app.infrastructure.db import session as db_session
    from app.infrastructure.db.models import SQLModel

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    real_engine = db_session._engine
    real_factory = db_session._session_factory
    db_session._engine = engine
    db_session._session_factory = factory
    try:
        yield engine
    finally:
        db_session._engine = real_engine
        db_session._session_factory = real_factory
        await engine.dispose()


async def _seed_task_and_run(session):
    """Insert a minimal ArticleTask + TaskRun with FKs satisfied and return
    ``(task_id, run_id)``. After the 2026-07-29 reversal, a task pins a
    STYLE VERSION (``style_version_id``), not the style group; we seed a
    style + one version, point ``current_version_id`` at it, and pin
    that version on the task. The provider FK is nullable so we skip it."""
    from app.adapters.persistence.style_repository import StyleRepositoryImpl
    from app.domain.style.style import WritingStyle, StyleVersion

    style = WritingStyle(name="t-style", owner_id=uuid.uuid4())
    version = StyleVersion(
        writing_style_id=style.id,
        description="t-version",
        source="MANUAL",
    )
    style.current_version_id = version.id
    repo = StyleRepositoryImpl(session)
    await repo.add_style(style)
    await repo.add_version(version)
    task = ArticleTask(
        topic="独立事务测试",
        style_version_id=version.id,
        llm_provider_config_id=None,
        created_by=uuid.uuid4(),
    )
    await ArticleTaskRepositoryImpl(session).add(task)
    run = TaskRun(task_id=task.id, run_index=1)
    await TaskRunRepositoryImpl(session).add(run)
    await session.flush()
    return task.id, run.id


async def test_persist_article_version_commits_on_return(db_setup):
    """CRITICAL contract — paragraphs are committed when the function
    returns, not held in a caller-owned session. SC-002 regression guard.
    """
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.nodes._persist import persist_article_version

    # Seed fixture rows via the test factory.
    async with transaction() as session:
        task_id, run_id = await _seed_task_and_run(session)

    # Call WITHOUT an outer transaction — the function owns its own.
    paragraphs_in = [
        {"paragraph_id": "p1", "ordinal": 1, "content_md": "段一。"},
        {"paragraph_id": "p2", "ordinal": 2, "content_md": "段二。"},
        {"paragraph_id": "p3", "ordinal": 3, "content_md": "段三。"},
    ]
    version = await persist_article_version(
        run_id=run_id,
        title="独立事务测试",
        paragraphs=paragraphs_in,
    )

    # Return value has expected attributes (proves expire_on_commit=False).
    assert version.id is not None
    assert version.task_id == task_id
    assert version.run_id == run_id
    assert version.version_index == 1
    assert version.title == "独立事务测试"

    # A NEW session (separate DB connection) must see the committed
    # paragraphs. This is the exact scenario the API server hits when
    # ``useParagraphs`` refetches after STAGE_COMPLETED.
    async with transaction() as fresh_session:
        paras = await ParagraphRepositoryImpl(fresh_session).list_for_version(version.id)
        assert len(paras) == 3, (
            f"expected 3 paragraphs visible to a separate connection after "
            f"persist_article_version returns, got {len(paras)} — SC-002 "
            f"draft-empty bug regressed"
        )
        assert {p.paragraph_id for p in paras} == {"p1", "p2", "p3"}
        assert paras[0].content_md == "段一。"
        assert paras[2].content_md == "段三。"


async def test_persist_article_version_survives_caller_rollback(db_setup):
    """Even when the caller's outer transaction rolls back (mimicking the
    graph's outer tx aborting mid-run), the paragraphs the function wrote
    are STILL committed — because the function owns its own transaction,
    not the caller's. This is the core guarantee."""
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.nodes._persist import persist_article_version

    async with transaction() as session:
        _task_id, run_id = await _seed_task_and_run(session)

    async with transaction() as caller_session:
        version = await persist_article_version(
            run_id=run_id,
            title="隔离测试",
            paragraphs=[
                {"paragraph_id": "x1", "ordinal": 1, "content_md": "x"},
            ],
        )
        # Caller rolls back — pretends the graph outer tx aborts.
        await caller_session.rollback()

    # Re-open a fresh session and verify the paragraphs DID commit.
    async with transaction() as fresh_session:
        paras = await ParagraphRepositoryImpl(fresh_session).list_for_version(version.id)
        assert len(paras) == 1, (
            "paragraphs must survive caller rollback — function owns its "
            "own transaction; otherwise SC-002 regresses"
        )
        assert paras[0].paragraph_id == "x1"


async def test_persist_article_version_rejects_missing_paragraph_id(db_setup):
    """Empty ``paragraph_id`` (after stripping) raises — same invariant the
    production code enforces. Defends against LLM emitting blank anchors."""
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.nodes._persist import persist_article_version

    async with transaction() as session:
        _task_id, run_id = await _seed_task_and_run(session)

    with pytest.raises(ValueError, match="paragraph without paragraph_id"):
        await persist_article_version(
            run_id=run_id,
            title="空 ID 测试",
            paragraphs=[{"paragraph_id": "  ", "ordinal": 1, "content_md": "x"}],
        )


async def test_persist_article_version_normalizes_duplicate_ordinals(db_setup):
    """Regression (rewrite-node UniqueViolation crash): when the LLM omits
    ``ordinal``, the ``ArticleParagraph`` schema default (1) lands on EVERY
    paragraph via ``model_dump()`` — so the payload arrives with all-1
    (or otherwise duplicated) ordinals. Trusting it verbatim inserts two rows
    with the same ``(article_version_id, ordinal)`` and trips the unique
    constraint on the second flush. The helper must assign sequential
    ordinals from list position regardless of the input values."""
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.nodes._persist import persist_article_version

    async with transaction() as session:
        _task_id, run_id = await _seed_task_and_run(session)

    # Mimic model_dump() output when the LLM omits ordinal: default 1 on all.
    paragraphs_in = [
        {"paragraph_id": "p1", "ordinal": 1, "content_md": "段一。"},
        {"paragraph_id": "p2", "ordinal": 1, "content_md": "段二。"},
        {"paragraph_id": "p3", "ordinal": 1, "content_md": "段三。"},
    ]
    version = await persist_article_version(
        run_id=run_id,
        title="重复 ordinal 测试",
        paragraphs=paragraphs_in,
    )

    async with transaction() as fresh_session:
        paras = await ParagraphRepositoryImpl(fresh_session).list_for_version(version.id)
        # No UniqueViolation raised — all three rows persisted.
        assert len(paras) == 3
        # Ordinals normalized to sequential 1..N by list position.
        assert [p.ordinal for p in paras] == [1, 2, 3]
        # Payload order preserved (stable sort on equal advisory ordinals).
        assert [p.paragraph_id for p in paras] == ["p1", "p2", "p3"]
        assert [p.content_md for p in paras] == ["段一。", "段二。", "段三。"]


async def test_persist_article_version_honours_explicit_ordinals(db_setup):
    """When the LLM emits valid, unique ordinals that differ from payload
    order, the stable-sort reorders by them so display order follows the
    model's intent (not raw payload position)."""
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.nodes._persist import persist_article_version

    async with transaction() as session:
        _task_id, run_id = await _seed_task_and_run(session)

    # Payload order A,B,C but explicit ordinals request B,A,C display order.
    paragraphs_in = [
        {"paragraph_id": "pA", "ordinal": 2, "content_md": "A"},
        {"paragraph_id": "pB", "ordinal": 1, "content_md": "B"},
        {"paragraph_id": "pC", "ordinal": 3, "content_md": "C"},
    ]
    version = await persist_article_version(
        run_id=run_id,
        title="显式 ordinal 测试",
        paragraphs=paragraphs_in,
    )

    async with transaction() as fresh_session:
        paras = await ParagraphRepositoryImpl(fresh_session).list_for_version(version.id)
        # list_for_version orders by ordinal ASC → display order B, A, C.
        assert [p.paragraph_id for p in paras] == ["pB", "pA", "pC"]
        assert [p.ordinal for p in paras] == [1, 2, 3]


async def test_persist_article_version_dedupes_duplicate_paragraph_ids(db_setup):
    """Regression: a real LLM can emit the same ``paragraph_id`` twice in one
    rewrite (esp. when shuffling paragraphs). Trusting it trips the
    ``(article_version_id, paragraph_id)`` unique constraint on the second
    insert. The helper keeps the FIRST occurrence's id (FR-011 canonical
    anchor for cross-version diff alignment) and suffixes later duplicates
    ``_<n>`` so no row is dropped and the constraint holds."""
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.nodes._persist import persist_article_version

    async with transaction() as session:
        _task_id, run_id = await _seed_task_and_run(session)

    # p1 appears twice; the second must be renamed. p2 is unique.
    paragraphs_in = [
        {"paragraph_id": "p1", "ordinal": 1, "content_md": "第一份 p1。"},
        {"paragraph_id": "p1", "ordinal": 2, "content_md": "重复 p1。"},
        {"paragraph_id": "p2", "ordinal": 3, "content_md": "p2。"},
    ]
    version = await persist_article_version(
        run_id=run_id,
        title="重复 paragraph_id 测试",
        paragraphs=paragraphs_in,
    )

    async with transaction() as fresh_session:
        paras = await ParagraphRepositoryImpl(fresh_session).list_for_version(version.id)
        # No UniqueViolation — all three rows persisted.
        assert len(paras) == 3
        ids = [p.paragraph_id for p in paras]
        # First p1 kept (canonical); later p1 suffixed; p2 untouched.
        assert ids == ["p1", "p1_2", "p2"]
        assert paras[0].content_md == "第一份 p1。"
        assert paras[1].content_md == "重复 p1。"
        # Ordinals still sequential (dedupe doesn't disturb ordering).
        assert [p.ordinal for p in paras] == [1, 2, 3]


async def test_persist_collapses_intra_paragraph_blank_lines(db_setup):
    """Regression (编辑膨胀 bug): 单段 content_md 内的 ``\\n\\n`` 会让编辑入口
    ``paragraphsToMarkdown(join \\n\\n) → _split_markdown_paragraphs(split \\n\\n)``
    往返时被误切成多段,段落数膨胀。persist 落库前必须把段内连续空行压成
    单换行,守住「段落 = 不含 ``\\n\\n`` 的块」契约。

    场景:LLM 输出 2 段,其中第 2 段内部含一个空行(loose list / 引用块 / 模型
    直接分段都常见)。落库后必须仍是 2 段,且第 2 段内部只剩单换行。
    """
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.nodes._persist import persist_article_version

    async with transaction() as session:
        _task_id, run_id = await _seed_task_and_run(session)

    paragraphs_in = [
        {"paragraph_id": "p1", "ordinal": 1, "content_md": "第一段,无空行。"},
        {
            "paragraph_id": "p2",
            "ordinal": 2,
            "content_md": "第二段第一行。\n\n第二段第二行(段内空行)。",
        },
    ]
    version = await persist_article_version(
        run_id=run_id,
        title="段内空行压平测试",
        paragraphs=paragraphs_in,
    )

    async with transaction() as fresh_session:
        paras = await ParagraphRepositoryImpl(fresh_session).list_for_version(version.id)
        # 段落数不变(仍 2 段):证明段内空行没被落库逻辑当段落分隔符误拆。
        assert len(paras) == 2, (
            f"段内 \\n\\n 应被压平,段落数应仍为 2,实际 {len(paras)} —— "
            f"编辑膨胀根因(段内空行被当作段落分隔符)回归"
        )
        # 第 2 段内部只剩单换行,无残留 \\n\\n。
        assert "\n\n" not in paras[1].content_md
        assert paras[1].content_md == "第二段第一行。\n第二段第二行(段内空行)。"


def test_normalize_paragraph_content_pure_function():
    """``_normalize_paragraph_content`` 纯函数边界:跨平台换行归一 + 连续空行
    压成单换行 + 首尾 strip。无需 DB,锁定规整语义本身。"""
    from app.infrastructure.langgraph.nodes._persist import _normalize_paragraph_content

    # \r\n (Windows) 归一为 \n
    assert _normalize_paragraph_content("a\r\nb") == "a\nb"
    # 单独 \r (老 Mac) 也归一
    assert _normalize_paragraph_content("a\rb") == "a\nb"
    # 连续空行(含 3+)压成单换行 —— 消除编辑膨胀根因
    assert _normalize_paragraph_content("a\n\n\nb") == "a\nb"
    # 段内空行压平
    assert _normalize_paragraph_content("行1\n\n行2") == "行1\n行2"
    # 首尾空白 strip
    assert _normalize_paragraph_content("\n\n内容\n\n") == "内容"
    # 无空行的普通内容原样(仅 strip)
    assert _normalize_paragraph_content("普通段落。") == "普通段落。"
    # 空串安全(不会因 strip 报错)
    assert _normalize_paragraph_content("") == ""
