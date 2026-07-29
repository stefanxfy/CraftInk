"""Regression test for GET /tasks/{id} serialization shadowing (2026-07-29).

Bug: ``apps/api/app/adapters/http/routes/tasks.py:316`` builds
``latest_version`` from a local named ``version``. A separate branch around
``tasks.py:267`` was reassigning that local to a *StyleVersion* (from
``style_repo.get_version``) to assemble the rich style snapshot. When the
task had a style bound (the post-0014 norm), the inner StyleVersion
overwrote the outer article version, and ``version.version_index`` raised
``AttributeError: 'StyleVersion' object has no attribute 'version_index'``
→ 500 on every GET /tasks/{id} for any style-bearing task.

This regression locks in the rename (``version`` → ``style_version`` in the
inner block) by exercising the route body end-to-end with fakes that mimic
the original layout: outer article version carries ``version_index``; inner
StyleVersion does NOT. If anyone ever restores the shadowing rename, this
test fails immediately with the same 500 the prod server printed.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

import pytest

# Import the route module so we can monkey-patch its private ``_container``.
from app.adapters.http.routes import tasks as tasks_route
from app.application.queries.task_queries import GetTaskDetailQuery
from app.domain.style.style import StyleVersion, WritingStyle
from app.domain.task.article_task import ArticleTask
from app.domain.task.task_run import ArticleVersion, TaskRun


# ---------- fakes ----------


class _FakeStyleRepo:
    """Carries one StyleVersion + its parent WritingStyle. Crucially:
    ``StyleVersion`` has NO ``version_index`` attribute — mirroring the
    real domain shape so the shadowing bug would actually surface here."""

    def __init__(self, style: WritingStyle, version: StyleVersion) -> None:
        self._style = style
        self._version = version

    async def get_version(self, version_id):
        return self._version

    async def get_style(self, style_id):
        return self._style


class _FakeUsageService:
    """Returns just enough shape so the route assembles ``usage`` block."""

    class _Agg:
        def as_dict(self) -> dict[str, Any]:
            return {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "elapsed_ms": 0,
                "runs_with_metrics": 0,
            }

    async def aggregate(self, task_id):
        return self._Agg()

    async def breakdown(self, task_id):
        return []


@pytest.fixture
def fake_deps(monkeypatch):
    """Patch ``tasks._container`` to return fakes carrying a style snapshot.

    Yields a dict with the controlling fixtures so the test can swap the
    article version (the variable under test) per assertion.
    """
    deps_template: dict[str, Any] = {
        # ``task_detail`` is set per-test. Other deps below are shared.
        "task_detail": None,
        "style_repo": None,
        "usage_service": _FakeUsageService(),
    }

    monkeypatch.setattr(tasks_route, "_container", lambda _session: deps_template)

    # Hand the test a callback: tests register a style + version via this
    # before patching task_detail, then assert against the same fixtures.
    def _install(style: WritingStyle, version: StyleVersion) -> None:
        deps_template["style_repo"] = _FakeStyleRepo(style, version)

    deps_template["_install"] = _install  # type: ignore[assignment]
    return deps_template


def _build_style_with_version() -> tuple[WritingStyle, StyleVersion, uuid.UUID]:
    """Build a style + its one version and align the version's id so the
    test can pass ``task.style_version_id`` and have ``get_version`` round-trip."""
    style = WritingStyle(name="回归测试风格")
    version = StyleVersion(
        writing_style_id=style.id,
        description="风格描述 V1",
        source="MANUAL",
        version_label="v1",
    )
    # Use the version's own UUID for the task pin so style_repo.get_version
    # returns the same object the route just looked up.
    return style, version, version.id


def _make_article_version(*, version_index: int, status: str = "DRAFT") -> ArticleVersion:
    return ArticleVersion(
        task_id=uuid.uuid4(),
        version_index=version_index,
        status=status,
    )


def _make_task(*, style_version_id: uuid.UUID | None) -> ArticleTask:
    return ArticleTask(
        topic="回归测试主题",
        status="RUNNING",
        style_version_id=style_version_id,
    )


def _make_run() -> TaskRun:
    return TaskRun(
        task_id=uuid.uuid4(),
        run_index=1,
        status="RUNNING",
        started_at=datetime.now(timezone.utc),
    )


@pytest.mark.asyncio
async def test_latest_version_index_is_articles_not_styles(fake_deps):
    """When the task binds a style, ``latest_version.version_index`` must
    come from the ARTICLE version (``version_index=3`` here), NOT the
    StyleVersion — which has no such field. Pre-fix: AttributeError → 500.
    """
    style, style_version, style_version_id = _build_style_with_version()
    fake_deps["_install"](style, style_version)  # type: ignore[arg-type]

    article_v = _make_article_version(version_index=3)
    task = _make_task(style_version_id=style_version_id)

    async def _task_detail(_query):
        return task, _make_run(), article_v

    fake_deps["task_detail"] = type("_H", (), {"handle": staticmethod(_task_detail)})()

    result = await tasks_route.get_task(
        task_id=task.id,
        session=None,  # _container is patched to ignore the session arg
    )

    latest = result["data"]["latest_version"]
    assert latest is not None
    # The ArticleVersion carried version_index=3 — if the route shadowed
    # `version` with StyleVersion this line would 500, not 3.
    assert latest["version_index"] == 3
    assert latest["status"] == "DRAFT"

    # And the rich style snapshot should be populated too — proves the inner
    # block still ran (we replaced the shadowed locals there).
    assert result["data"]["style"] is not None
    assert result["data"]["style"]["style_version_id"] == str(style_version_id)
    assert result["data"]["style"]["style_name"] == "回归测试风格"


@pytest.mark.asyncio
async def test_latest_version_none_when_no_article_version(fake_deps):
    """No article version ever produced → ``latest_version`` must be None,
    not crash with AttributeError. Same shadowing code path: the inner
    block still runs (style is bound) so ``version`` was being clobbered."""

    style, style_version, style_version_id = _build_style_with_version()
    fake_deps["_install"](style, style_version)  # type: ignore[arg-type]

    task = _make_task(style_version_id=style_version_id)

    async def _task_detail(_query):
        # No article version yet.
        return task, _make_run(), None

    fake_deps["task_detail"] = type("_H", (), {"handle": staticmethod(_task_detail)})()

    result = await tasks_route.get_task(task_id=task.id, session=None)
    assert result["data"]["latest_version"] is None
    # style snapshot still emitted.
    assert result["data"]["style"] is not None
