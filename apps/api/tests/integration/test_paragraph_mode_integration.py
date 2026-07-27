"""paragraph_mode (ReAct 分段生成) 端到端 integration (deterministic)。

验证 ``paragraph_mode=True`` 时 graph 走分段 ReAct 循环:
  - draft / rewrite 都逐段生成 (deterministic stand-in 产出 p1/p2/p3,靠
    ``<written_paragraphs count="N">`` 回传上下文驱动循环终止);
  - 拼成完整 ArticleVersion,reflect 正常评审 (聚合 AIMessage 形状与
    DraftArticle/RewriteArticle 一致 → 对下游透明);
  - 跨 rewrite 段落 id 稳定 (FR-011) —— rewrite 分段按 prior_ids 对齐。

与 ``test_paragraph_id_stability`` 互补:那个测一次性路径,本文件测分段路径。
Real PG (no mock) per the user's directive.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.integration.conftest import create_task  # noqa: E402

pytestmark = pytest.mark.asyncio


async def _run_paragraph_mode_task(client, prereqs, topic, *, max_rounds: int):
    """Create a task, force ``paragraph_mode=True`` + ``max_reflection_rounds``,
    then drive the graph via ``_run_draft_only_async`` (deterministic)."""
    from app.adapters.persistence.task_repository import ArticleTaskRepositoryImpl
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.draft_only import _run_draft_only_async

    task_id, run_id = await create_task(client, prereqs, topic)
    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        task.max_reflection_rounds = max_rounds
        task.paragraph_mode = True
        await ArticleTaskRepositoryImpl(session).update(task)
    await _run_draft_only_async(uuid.UUID(task_id), uuid.UUID(run_id))
    return task_id, run_id


async def test_paragraph_mode_produces_stable_ids(app_client, seeded_prereqs):
    """paragraph_mode=True: 分段循环产出完整段落,跨 rewrite id 稳定 (FR-011)。

    deterministic stand-in 的分段模式固定产出 p1/p2/p3 三段 (is_finished 在
    第 3 段终止),rewrite 按 prior_ids 对齐 → 跨版本锚点一致。这覆盖了
    draft + rewrite 两条分段分支 + reflect 对聚合 AIMessage 的透明性。"""
    from app.adapters.persistence.paragraph_repository import ParagraphRepositoryImpl
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ArticleVersionRepositoryImpl,
    )
    from app.infrastructure.db.session import transaction

    _, client, _ = app_client
    task_id, _ = await _run_paragraph_mode_task(
        client, seeded_prereqs, "分段模式 e2e", max_rounds=3
    )

    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        versions = await ArticleVersionRepositoryImpl(session).list_for_task(task.id)
        # Draft + ≥1 rewrite → 至少 2 个版本 (deterministic ai_score=78 < 90)。
        assert len(versions) >= 2, f"expected ≥2 versions, got {len(versions)}"
        expected = {"p1", "p2", "p3"}
        for v in versions:
            paragraphs = await ParagraphRepositoryImpl(session).list_for_version(v.id)
            ids = {p.paragraph_id for p in paragraphs}
            assert ids == expected, (
                f"version {v.version_index} paragraph_ids {ids} != expected {expected}"
            )


__all__ = []
