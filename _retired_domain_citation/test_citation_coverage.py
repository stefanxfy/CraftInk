"""T107 — citation coverage ≥90% (US5 / FR-011 / SC-002).

SC-002 requires ≥90% of paragraphs to carry at least one citable
reference. The full graph run via ``DeterministicLlmProvider`` produces
paragraphs where every paragraph has a citation (the stand-in provider
emits one citation per paragraph by design), so the coverage must clear
the 0.9 bar.

Per the user's hard constraint (no fake data sources / no mocks) this
"unit"-labelled test runs against the real ``craftink_test`` PG: it
creates a task, runs the reflection graph end-to-end, then calls
``CitationService.coverage`` against the resulting article version.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.integration.conftest import create_task  # noqa: E402


pytestmark = pytest.mark.asyncio


async def _run_task(client, prereqs, topic):
    from app.infrastructure.langgraph.draft_only import _run_draft_only_async

    task_id, run_id = await create_task(client, prereqs, topic)
    await _run_draft_only_async(uuid.UUID(task_id), uuid.UUID(run_id))
    return task_id, run_id


async def test_coverage_meets_90_percent_threshold(app_client, seeded_prereqs):
    """Every paragraph produced by the deterministic provider carries a
    citation, so coverage should be 1.0 (well above the 0.9 SC-002 bar)."""
    from app.application.services.citation_service import CitationService
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ArticleVersionRepositoryImpl,
    )
    from app.infrastructure.db.session import transaction

    _, client, _ = app_client
    task_id, run_id = await _run_task(client, seeded_prereqs, "引用覆盖率测试")

    # Resolve the latest article version id from the task.
    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        assert task is not None
        # The graph persists at least one ArticleVersion; grab the latest.
        versions = await ArticleVersionRepositoryImpl(session).list_for_task(task.id)
        assert len(versions) >= 1, f"graph produced no versions: {versions}"
        latest = max(versions, key=lambda v: v.version_index)

        coverage = await CitationService(session).coverage(latest.id)
        assert coverage >= 0.9, f"coverage {coverage:.2%} below SC-002 90% bar"


async def test_coverage_zero_when_no_citations(app_client, seeded_prereqs):
    """Edge case: a version with paragraphs but zero citations reports
    coverage 0.0 (not a div-by-zero, not NaN). We seed such a version
    directly rather than via the graph (the provider always cites)."""
    from app.adapters.persistence.citation_repository import ParagraphRepositoryImpl
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ArticleVersionRepositoryImpl,
        TaskRunRepositoryImpl,
    )
    from app.application.services.citation_service import CitationService
    from app.domain.citation.citation import Paragraph
    from app.domain.task.task_run import ArticleVersion
    from app.infrastructure.db.session import transaction

    _, client, _ = app_client
    task_id, run_id = await _run_task(client, seeded_prereqs, "空引用版本")

    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        runs = await TaskRunRepositoryImpl(session).list_for_task(task.id)
        run = runs[0]
        # Create a fresh uncited version.
        new_version = ArticleVersion(
            task_id=task.id,
            run_id=run.id,
            version_index=99,
            status="DRAFT",
        )
        await ArticleVersionRepositoryImpl(session).add(new_version)
        # Two paragraphs, no citations.
        for i in range(2):
            await ParagraphRepositoryImpl(session).add(
                Paragraph(
                    article_version_id=new_version.id,
                    paragraph_id=f"uncited-{i}",
                    ordinal=i + 1,
                    content_md=f"段落 {i+1}，无引用。",
                )
            )

        coverage = await CitationService(session).coverage(new_version.id)
        assert coverage == 0.0


async def test_coverage_empty_version_returns_zero(app_client, seeded_prereqs):
    """A version with no paragraphs at all reports 0.0 (the service
    guards the div-by-zero explicitly)."""
    from app.adapters.persistence.task_repository import (
        ArticleTaskRepositoryImpl,
        ArticleVersionRepositoryImpl,
        TaskRunRepositoryImpl,
    )
    from app.application.services.citation_service import CitationService
    from app.domain.task.task_run import ArticleVersion
    from app.infrastructure.db.session import transaction

    _, client, _ = app_client
    task_id, _ = await _run_task(client, seeded_prereqs, "空段落版本")

    async with transaction() as session:
        task = await ArticleTaskRepositoryImpl(session).get(uuid.UUID(task_id))
        runs = await TaskRunRepositoryImpl(session).list_for_task(task.id)
        run = runs[0]
        empty_version = ArticleVersion(
            task_id=task.id,
            run_id=run.id,
            version_index=100,
            status="DRAFT",
        )
        await ArticleVersionRepositoryImpl(session).add(empty_version)

        coverage = await CitationService(session).coverage(empty_version.id)
        assert coverage == 0.0
