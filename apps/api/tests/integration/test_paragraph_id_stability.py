"""T108 — paragraph_id stability across versions (US5 / FR-011).

FR-011 requires that when the RewriteNode produces a new ArticleVersion,
the stable ``paragraph_id`` anchors (p1/p2/p3) are PRESERVED so the
reviewer UI's paragraph trace stays consistent across rewrites.

This test runs the reflection graph end-to-end (which produces a draft
v1, then rewrites to v2/v3 while ai_score < threshold), then asserts:

  1. every version carries the same set of paragraph_ids,
  2. the RewriteNode's defensive fallback re-stamps the prior anchors
     when the LLM omits/shuffles them.

Per-paragraph citation rebuilding (FR-011 was previously paired with) was
removed in phase 2 — see the ``selected_material_ids`` article-level
tracking that replaces it.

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


async def _run_task(client, prereqs, topic, *, max_rounds: int):
    from app.infrastructure.langgraph.draft_only import _run_draft_only_async

    task_id, run_id = await create_task(client, prereqs, topic)
    # Override max_reflection_rounds via the task row so the graph does
    # at least one rewrite before the budget stops it (ai_score stays 78
    # from the deterministic provider, below the 90 pass bar).
    from app.adapters.persistence.task_repository import ArticleTaskRepositoryImpl
    from app.infrastructure.db.session import transaction

    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        task.max_reflection_rounds = max_rounds
        await ArticleTaskRepositoryImpl(session).update(task)

    await _run_draft_only_async(uuid.UUID(task_id), uuid.UUID(run_id))
    return task_id, run_id


async def test_paragraph_ids_stable_across_versions(app_client, seeded_prereqs):
    """Every ArticleVersion produced in one run shares the p1/p2/p3 anchors.
    The deterministic provider emits the same paragraph_ids in draft +
    rewrite bodies, and the RewriteNode's defensive fallback preserves
    them when a real provider shuffles. FR-011."""
    from app.adapters.persistence.paragraph_repository import ParagraphRepositoryImpl
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ArticleVersionRepositoryImpl,
    )
    from app.infrastructure.db.session import transaction

    _, client, _ = app_client
    task_id, _ = await _run_task(
        client, seeded_prereqs, "段落 ID 稳定性测试", max_rounds=3
    )

    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        versions = await ArticleVersionRepositoryImpl(session).list_for_task(task.id)
        # Draft + ≥1 rewrite → at least 2 versions.
        assert len(versions) >= 2, f"expected ≥2 versions, got {len(versions)}"

        # Collect the paragraph_id set per version.
        ids_per_version: dict[int, set[str]] = {}
        for v in versions:
            paragraphs = await ParagraphRepositoryImpl(session).list_for_version(v.id)
            ids_per_version[v.version_index] = {p.paragraph_id for p in paragraphs}

        # Every version must carry the canonical p1/p2/p3 anchors.
        expected = {"p1", "p2", "p3"}
        for vidx, ids in ids_per_version.items():
            assert ids == expected, (
                f"version {vidx} paragraph_ids {ids} != expected {expected}"
            )


async def test_rewrite_preserves_ids_even_when_llm_drops_them(app_client, seeded_prereqs):
    """Unit-flavoured integration: feed the RewriteNode a provider that
    OMITS paragraph_ids, and confirm the defensive fallback re-stamps
    the prior version's anchors. This is the FR-011 robustness guarantee
    a real (unpredictable) LLM relies on."""
    from langchain_core.messages import AIMessage

    from app.infrastructure.langgraph.nodes._state import (
        K_CURRENT_PARAGRAPHS,
        K_ROUND_INDEX,
        K_RUN_ID,
        K_TASK_ID,
        NodeContext,
    )
    from app.infrastructure.langgraph.nodes.rewrite import rewrite
    from app.infrastructure.langgraph.schemas import ArticleParagraph, RewriteArticle

    _, client, _ = app_client
    task_id, _ = await _run_task(
        client, seeded_prereqs, "fallback 测试", max_rounds=2
    )

    class _DroppingChatModel:
        """Fake langchain ``BaseChatModel`` whose tool-call omits
        ``paragraph_id`` — rewrite must re-stamp from prior state."""
        name = "dropping"
        model_name = "dropping-v1"
        model = "dropping-v1"

        def bind_tools(self, tools, **kwargs):
            return self

        async def ainvoke(self, messages, **kwargs):
            body = RewriteArticle(
                paragraphs=[
                    ArticleParagraph(paragraph_id="", ordinal=1, content_md="修订段一(无 ID)。"),
                    ArticleParagraph(paragraph_id="", ordinal=2, content_md="修订段二(无 ID)。"),
                    ArticleParagraph(paragraph_id="", ordinal=3, content_md="修订段三(无 ID)。"),
                ],
                retrieval_queries=[],
            )
            return AIMessage(
                content="",
                tool_calls=[{"name": "RewriteArticle", "args": body.model_dump(), "id": "call-drop"}],
            )

    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        TaskRunRepositoryImpl,
    )
    from app.infrastructure.db.session import transaction

    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        runs = await TaskRunRepositoryImpl(session).list_for_task(task.id)
        run = runs[0]

        prior_paragraphs = [
            {"paragraph_id": "p1", "ordinal": 1, "content_md": "原段一。"},
            {"paragraph_id": "p2", "ordinal": 2, "content_md": "原段二。"},
            {"paragraph_id": "p3", "ordinal": 3, "content_md": "原段三。"},
        ]
        # K_ROUND_INDEX=2 → stage_key=REWRITE_2,避开 graph 已产的 REWRITE_1
        # 唯一约束 (run_id, stage_key);本 test 只验 fallback,不关心 round 编号。
        state = {
            K_RUN_ID: run.id,
            K_TASK_ID: task.id,
            K_ROUND_INDEX: 2,
            K_CURRENT_PARAGRAPHS: prior_paragraphs,
        }
        ctx = NodeContext(session=session, provider=_DroppingChatModel())
        result = await rewrite(state, ctx=ctx)
        produced = result[K_CURRENT_PARAGRAPHS]
        produced_ids = [p["paragraph_id"] for p in produced]
        assert produced_ids == ["p1", "p2", "p3"], (
            f"fallback did not re-stamp ids; got {produced_ids}"
        )