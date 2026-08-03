"""Integration tests for ``PATCH /v1/article-versions/{id}/body`` — human
editing of the latest article body.

Real PG (no mock) per the user's directive. Uses an isolated fixture
``body_edit_client`` that seeds an ArticleTask + ArticleVersion + 3 Paragraphs
directly via ORM (so we don't have to drive the LLM graph), exposes the
``client`` and identifiers, and lets each test mutate ``task.status`` as
needed (e.g. to simulate RUNNING).
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.infrastructure.db.models import (  # noqa: E402
    ArticleTaskORM,
    ArticleVersionORM,
    LlmProviderConfigORM,
    ParagraphORM,
    TaskRunORM,
    WritingStyleORM,
    WritingStyleVersionORM,
)


pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def body_edit_client():
    from app.infrastructure.db import session as db_session
    from app.infrastructure.db.session import get_session
    from app.main import create_app

    engine = create_async_engine(
        "postgresql+asyncpg://craftink@localhost:5432/craftink_test",
        echo=False,
        pool_size=2,
        max_overflow=4,
    )
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    async with engine.begin() as conn:
        result = await conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        )
        tables = [row[0] for row in result.fetchall()]
        if tables:
            await conn.execute(
                text(
                    f'TRUNCATE TABLE {", ".join(f"\"{t}\"" for t in tables)} '
                    "RESTART IDENTITY CASCADE"
                )
            )

    owner_id = uuid.uuid4()
    task_id = uuid.uuid4()
    run_id = uuid.uuid4()
    version_id = uuid.uuid4()
    style_id = uuid.uuid4()
    style_version_id = uuid.uuid4()
    provider_id = uuid.uuid4()

    async with factory() as s:
        # Style + version (style_version_id 是 article_tasks 的 FK 目标,
        # 缺它会触发 NOT NULL 违反)
        s.add(
            WritingStyleVersionORM(
                id=style_version_id,
                writing_style_id=style_id,
                description="edit-body 风格描述",
                source="MANUAL",
                version_label="default",
                created_by=owner_id,
            )
        )
        s.add(
            WritingStyleORM(
                id=style_id,
                name="edit-body-style",
                owner_id=owner_id,
                current_version_id=style_version_id,
            )
        )
        s.add(
            LlmProviderConfigORM(
                id=provider_id,
                display_name="stub",
                base_url="http://stub/v1",
                api_key_ciphertext="stub",
                model_name="stub-model",
            )
        )
        await s.flush()
        s.add(
            ArticleTaskORM(
                id=task_id,
                owner_id=owner_id,
                created_by=owner_id,
                topic="body edit test",
                status="WAITING_REVIEW",
                max_reflection_rounds=1,
                style_version_id=style_version_id,
                llm_provider_config_id=provider_id,
            )
        )
        await s.flush()
        s.add(
            TaskRunORM(
                id=run_id, task_id=task_id, run_index=1, status="COMPLETED"
            )
        )
        await s.flush()
        s.add(
            ArticleVersionORM(
                id=version_id,
                task_id=task_id,
                run_id=run_id,
                version_index=1,
                status="WAITING_REVIEW",
            )
        )
        await s.flush()
        # Seed 3 paragraphs with stable paragraph_id p1/p2/p3.
        for ordinal, content in [
            (1, "原始段落一的内容。"),
            (2, "原始段落二的内容。"),
            (3, "原始段落三的内容。"),
        ]:
            s.add(
                ParagraphORM(
                    id=uuid.uuid4(),
                    article_version_id=version_id,
                    paragraph_id=f"p{ordinal}",
                    ordinal=ordinal,
                    content_md=content,
                )
            )
        await s.commit()

    real_engine = db_session._engine
    real_factory = db_session._session_factory
    db_session._engine = engine
    db_session._session_factory = factory

    app = create_app()

    async def _override():
        async with factory() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_session] = _override

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield {
                "client": client,
                "task_id": task_id,
                "version_id": version_id,
                "engine": engine,
                "factory": factory,
            }
    finally:
        app.dependency_overrides.clear()
        db_session._engine = real_engine
        db_session._session_factory = real_factory
        await engine.dispose()


async def _set_task_status(factory, task_id, status: str) -> None:
    async with factory() as s:
        row = (
            await s.execute(
                select(ArticleTaskORM).where(ArticleTaskORM.id == task_id)
            )
        ).scalar_one()
        row.status = status
        await s.commit()


async def test_edit_body_updates_content_same_count(body_edit_client) -> None:
    """改全文,段落数从 3 保持 3,content_md 已更新;ordinal 仍 1..N。"""
    client = body_edit_client["client"]
    version_id = body_edit_client["version_id"]
    new_text = (
        "改后段落一(已修订)。\n\n"
        "改后段落二(已修订)。\n\n"
        "改后段落三(已修订)。"
    )
    resp = await client.patch(
        f"/v1/article-versions/{version_id}/body",
        json={"content_md": new_text},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["paragraph_count"] == 3
    paragraphs = data["paragraphs"]
    assert [p["ordinal"] for p in paragraphs] == [1, 2, 3]
    assert [p["content_md"] for p in paragraphs] == [
        "改后段落一(已修订)。",
        "改后段落二(已修订)。",
        "改后段落三(已修订)。",
    ]


async def test_edit_body_reduces_paragraphs_with_ack(body_edit_client) -> None:
    """段落数从 3 减到 1,带 acknowledge_loss=true 应通过。"""
    client = body_edit_client["client"]
    version_id = body_edit_client["version_id"]
    new_text = "只剩这一段。\n\n" * 1
    resp = await client.patch(
        f"/v1/article-versions/{version_id}/body",
        json={"content_md": new_text, "acknowledge_loss": True},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["paragraph_count"] == 1
    assert data["paragraphs"][0]["ordinal"] == 1
    assert data["paragraphs"][0]["content_md"] == "只剩这一段。"


async def test_edit_body_increases_paragraphs(body_edit_client) -> None:
    """段落数从 3 增到 5,新 paragraphs 落库,paragraph_id 唯一。"""
    client = body_edit_client["client"]
    version_id = body_edit_client["version_id"]
    new_text = "\n\n".join(
        [f"新增段落{i}。" for i in range(1, 6)]
    )
    resp = await client.patch(
        f"/v1/article-versions/{version_id}/body",
        json={"content_md": new_text},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["paragraph_count"] == 5
    assert [p["ordinal"] for p in data["paragraphs"]] == [1, 2, 3, 4, 5]
    paragraph_ids = [p["paragraph_id"] for p in data["paragraphs"]]
    assert len(set(paragraph_ids)) == 5  # 唯一


async def test_edit_body_empty_content_returns_422(body_edit_client) -> None:
    """content_md 全空白(切分后 0 段)→ 422。Field(min_length=1) + 切分后空
    都会触发,选 strip-后-全空 的路径。"""
    client = body_edit_client["client"]
    version_id = body_edit_client["version_id"]
    resp = await client.patch(
        f"/v1/article-versions/{version_id}/body",
        json={"content_md": "   \n\n   \n\n"},
    )
    # pydantic min_length=1 接受(长度 7>0),但 split 后 0 段 → 422
    assert resp.status_code == 422, resp.text
    err = resp.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"


async def test_edit_body_unknown_version_returns_404(body_edit_client) -> None:
    client = body_edit_client["client"]
    resp = await client.patch(
        f"/v1/article-versions/{uuid.uuid4()}/body",
        json={"content_md": "随便写点。"},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json()["error"]["code"] == "NOT_FOUND"


async def test_edit_body_running_task_returns_409(body_edit_client) -> None:
    """task.status=RUNNING 时拒绝编辑,409 TASK_NOT_EDITABLE。"""
    factory = body_edit_client["factory"]
    task_id = body_edit_client["task_id"]
    await _set_task_status(factory, task_id, "RUNNING")

    client = body_edit_client["client"]
    version_id = body_edit_client["version_id"]
    resp = await client.patch(
        f"/v1/article-versions/{version_id}/body",
        json={"content_md": "试图改。"},
    )
    assert resp.status_code == 409, resp.text
    err = resp.json()["error"]
    assert err["code"] == "TASK_NOT_EDITABLE"
    assert err["details"]["status"] == "RUNNING"


async def test_edit_body_reduces_paragraphs_without_ack_returns_409(
    body_edit_client,
) -> None:
    """段数减少但 acknowledge_loss=false → 409 PARAGRAPH_LOSS_NOT_ACKNOWLEDGED。"""
    client = body_edit_client["client"]
    version_id = body_edit_client["version_id"]
    resp = await client.patch(
        f"/v1/article-versions/{version_id}/body",
        json={"content_md": "只剩一段。"},
    )
    assert resp.status_code == 409, resp.text
    err = resp.json()["error"]
    assert err["code"] == "PARAGRAPH_LOSS_NOT_ACKNOWLEDGED"
    assert err["details"] == {"old_count": 3, "new_count": 1}


async def test_edit_body_db_state_after_edit(body_edit_client) -> None:
    """DB 校验:旧段落的 row id 已被删除/替换,新 row id 落库;ordinal 1..N
    严格递增;content_md 与请求一致。"""
    client = body_edit_client["client"]
    engine = body_edit_client["engine"]
    version_id = body_edit_client["version_id"]
    new_text = "A段。\n\nB段。\n\nC段。\n\nD段。"
    resp = await client.patch(
        f"/v1/article-versions/{version_id}/body",
        json={"content_md": new_text},
    )
    assert resp.status_code == 200, resp.text

    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, paragraph_id, ordinal, content_md FROM paragraphs "
                    "WHERE article_version_id = :vid ORDER BY ordinal ASC"
                ),
                {"vid": str(version_id)},
            )
        ).fetchall()
    ordinals = [r.ordinal for r in rows]
    assert ordinals == [1, 2, 3, 4]
    contents = [r.content_md for r in rows]
    assert contents == ["A段。", "B段。", "C段。", "D段。"]
    paragraph_ids = [r.paragraph_id for r in rows]
    assert len(set(paragraph_ids)) == 4
    # 4 个 row 都已落库(没有 missing row)
    assert len(rows) == 4


async def test_edit_roundtrip_stable_after_persist_normalize(body_edit_client) -> None:
    """端到端回归(编辑膨胀 bug):LLM 在单段内输出空行时,``_persist`` 落库前
    normalize 把段内 ``\\n\\n`` 压平,使「前端预填 join ``\\n\\n`` → 保存 split
    ``\\n\\n``」往返段落数恒定。

    场景:模拟 LLM 输出 2 段,第 2 段内部含一个空行(膨胀根因)。经真实
    ``persist_article_version`` 落库后:
      1. DB 里每段已无 ``\\n\\n``(生成侧 ``_normalize_paragraph_content`` 生效);
      2. 走真实编辑路由 round-trip(读回 → 前端 join → PATCH 原样保存),
         段落数仍为 2,不会膨胀成 3。
    """
    from app.adapters.persistence.paragraph_repository import ParagraphRepositoryImpl
    from app.adapters.persistence.task_repository import TaskRunRepositoryImpl
    from app.infrastructure.langgraph.nodes._persist import persist_article_version

    factory = body_edit_client["factory"]
    client = body_edit_client["client"]
    task_id = body_edit_client["task_id"]

    # 取 task 的 latest run 供 _persist 落库。
    async with factory() as s:
        run = await TaskRunRepositoryImpl(s).latest_for_task(task_id)
    assert run is not None, "fixture 应已 seed 一个 TaskRun"
    run_id = run.id

    # LLM 输出:第 2 段内部含空行 —— 膨胀根因场景。
    paragraphs_in = [
        {"paragraph_id": "p1", "ordinal": 1, "content_md": "结论先行。"},
        {
            "paragraph_id": "p2",
            "ordinal": 2,
            "content_md": "依据一。\n\n依据二(段内空行)。",
        },
    ]
    version = await persist_article_version(
        run_id=run_id,
        title="round-trip 测试",
        paragraphs=paragraphs_in,
    )

    # 1. 读回:验证生成侧 normalize 已把段内 \n\n 压平。
    async with factory() as s:
        paras = await ParagraphRepositoryImpl(s).list_for_version(version.id)
    assert len(paras) == 2
    assert all("\n\n" not in p.content_md for p in paras), (
        "生成侧 _normalize_paragraph_content 应压平段内空行"
    )

    # 2. 模拟前端 EditArticleBodyButton::paragraphsToMarkdown = join('\n\n')。
    content_md = "\n\n".join(p.content_md.strip() for p in paras)

    # 3. 原样 PATCH(用户没改内容,直接保存)。
    resp = await client.patch(
        f"/v1/article-versions/{version.id}/body",
        json={"content_md": content_md, "acknowledge_loss": False},
    )
    assert resp.status_code == 200, resp.text

    # 4. 段落数恒定(2 → 2):段内空行已被 normalize,split 不会误拆。
    assert resp.json()["data"]["paragraph_count"] == 2, (
        "编辑 round-trip 段落数应恒定 —— 段内空行已由生成侧 normalize 压平,"
        "膨胀根因修复回归"
    )
