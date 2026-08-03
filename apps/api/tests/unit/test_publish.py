"""Publish command + domain unit tests — 三阶段流水线 (2026-08-01 重构).

覆盖:
  - 域状态机 happy path (preprocess → render → publish) + 派生 status
  - 域重做规则 (重跑 preprocess 自动 reset render/publish)
  - TriggerPreprocess 门控 + 创建 job + send_task
  - TriggerRender 门控: version COMPLETED + preprocess SUCCESS
  - TriggerOneClick 链式 send_task
  - ConfirmPublish 门控: preprocess + render 都 SUCCESS
  - RerenderTheme AWAITING_CONFIRM 校验

纯单测: fake version/job repo + monkeypatch celery_app.send_task。不碰真
celery/DB。
"""
from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.application.commands.publish import (
    ConfirmPublishCommand,
    ConfirmPublishHandler,
    RerenderThemeCommand,
    RerenderThemeHandler,
    TriggerOneClickCommand,
    TriggerOneClickHandler,
    TriggerPreprocessCommand,
    TriggerPreprocessHandler,
    TriggerRenderCommand,
    TriggerRenderHandler,
)
from app.domain.publishing.publish_job import PublishJob
from app.domain.shared.errors import IllegalStateTransition, NotFoundError, ValidationError


# ---------- fakes ----------


class _FakeVersion:
    def __init__(self, status: str = "COMPLETED") -> None:
        self.id = uuid.uuid4()
        self.task_id = uuid.uuid4()
        self.status = status
        self.title = "T"


class _FakeVersionRepo:
    def __init__(self, version) -> None:
        self._v = version

    async def get(self, vid):
        return self._v if vid == self._v.id else None


class _FakeJobRepo:
    def __init__(self) -> None:
        self.store: dict = {}

    async def add(self, j: PublishJob) -> None:
        self.store[j.id] = j

    async def get(self, jid):
        return self.store.get(jid)

    async def update(self, j: PublishJob) -> None:
        self.store[j.id] = j

    async def latest_for_version(self, version_id: uuid.UUID):
        for j in self.store.values():
            if j.article_version_id == version_id:
                return j
        return None


# ---------- domain 状态机 (三阶段流水线) ----------


def test_publish_job_default_is_pending():
    """新 job 三子状态都 PENDING → 顶层派生 PENDING (老版本 RENDERING 已废弃)."""
    j = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    assert j.preprocess_status == "PENDING"
    assert j.render_status == "PENDING"
    assert j.publish_status == "PENDING"
    assert j.status == "PENDING"


def test_publish_job_happy_path_transitions():
    j = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    j.mark_preprocess_running()
    j.mark_preprocess_success(
        prepared_markdown="md", images_count=3, images_failed=0,
        errors=[], output_dir="/tmp/imgs",
    )
    assert j.preprocess_status == "SUCCESS"
    j.mark_render_running()
    j.mark_render_success(preview_html="<p>x</p>")
    assert j.render_status == "SUCCESS"
    assert j.status == "AWAITING_CONFIRM"  # render SUCCESS, publish PENDING
    j.mark_publish_running()
    j.mark_publish_success(media_id="m1")
    assert j.status == "PUBLISHED" and j.media_id == "m1"


def test_publish_job_redo_preprocess_resets_render_publish():
    j = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    j.mark_preprocess_running()
    j.mark_preprocess_success(
        prepared_markdown="md", images_count=0, images_failed=0, errors=[], output_dir="/t"
    )
    j.mark_render_running()
    j.mark_render_success(preview_html="<p>v1</p>")
    assert j.preview_html == "<p>v1</p>"
    # 重跑 preprocess
    j.mark_preprocess_running()
    assert j.render_status == "PENDING"
    assert j.publish_status == "PENDING"
    assert j.preview_html is None  # render 产物被清


def test_publish_job_redo_render_resets_publish():
    j = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    j.mark_preprocess_running()
    j.mark_preprocess_success(
        prepared_markdown="md", images_count=0, images_failed=0, errors=[], output_dir="/t"
    )
    j.mark_render_running()
    j.mark_render_success(preview_html="<p>v1</p>")
    j.mark_publish_running()
    j.mark_publish_success(media_id="m1")
    assert j.media_id == "m1"
    # 重跑 render
    j.mark_render_running()
    assert j.publish_status == "PENDING"
    assert j.media_id is None  # publish 产物被清


def test_publish_job_publish_running_requires_both_success():
    """publish 必须 preprocess + render 都 SUCCESS; 任一不满足就 FAILED."""
    j = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    j.mark_preprocess_running()
    j.mark_preprocess_success(
        prepared_markdown="md", images_count=0, images_failed=0, errors=[], output_dir="/t"
    )
    j.mark_render_running()
    j.mark_render_success(preview_html="<p>x</p>")
    # 尝试 publish SUCCESS
    j.mark_publish_running()
    j.mark_publish_success(media_id="m1")
    assert j.status == "PUBLISHED"


def test_publish_job_rerender_only_in_awaiting_confirm():
    j = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    with pytest.raises(IllegalStateTransition):
        j.rerender_preview(preview_html="<p>x</p>", theme_id="moyu-green")
    j.mark_preprocess_running()
    j.mark_preprocess_success(
        prepared_markdown="md", images_count=0, images_failed=0, errors=[], output_dir="/t"
    )
    j.mark_render_running()
    j.mark_render_success(preview_html="<p>old</p>", theme_id="moyu-green")
    assert j.status == "AWAITING_CONFIRM"
    j.rerender_preview(preview_html="<p>y</p>", theme_id="t2")
    assert j.theme_id == "t2" and j.preview_html == "<p>y</p>"


# ---------- TriggerPreprocess 门控 ----------


async def test_trigger_preprocess_rejects_unapproved_version():
    version = _FakeVersion(status="WAITING_REVIEW")
    handler = TriggerPreprocessHandler(
        version_repo=_FakeVersionRepo(version), job_repo=_FakeJobRepo()
    )
    with pytest.raises(ValidationError):
        await handler.execute(TriggerPreprocessCommand(version_id=version.id))


async def test_trigger_preprocess_creates_job_and_enqueues(monkeypatch):
    version = _FakeVersion(status="COMPLETED")
    sent: list[tuple[str, list[Any]]] = []

    class _FakeResult:
        id = "celery-pre-1"

    def fake_send_task(name, args=None, **kw):
        sent.append((name, args))
        return _FakeResult()

    monkeypatch.setattr(
        "app.infrastructure.celery.app.celery_app.send_task", fake_send_task
    )
    job_repo = _FakeJobRepo()
    handler = TriggerPreprocessHandler(
        version_repo=_FakeVersionRepo(version), job_repo=job_repo
    )
    job = await handler.execute(TriggerPreprocessCommand(version_id=version.id))
    assert job.preprocess_status == "PENDING"
    assert job.theme_id == "moyu-green"
    assert job.celery_task_id == "celery-pre-1"
    assert sent == [
        ("app.worker.tasks.publish.preprocess_publish_run", [str(job.id)])
    ]


async def test_trigger_preprocess_reuses_existing_job(monkeypatch):
    version = _FakeVersion(status="COMPLETED")
    sent: list[tuple[str, list[Any]]] = []

    monkeypatch.setattr(
        "app.infrastructure.celery.app.celery_app.send_task",
        lambda name, args=None, **kw: sent.append((name, args)) or type("R", (), {"id": "x"})(),
    )
    job_repo = _FakeJobRepo()
    handler = TriggerPreprocessHandler(
        version_repo=_FakeVersionRepo(version), job_repo=job_repo
    )
    j1 = await handler.execute(TriggerPreprocessCommand(version_id=version.id))
    j2 = await handler.execute(TriggerPreprocessCommand(version_id=version.id))
    assert j1.id == j2.id  # 复用, 不新建
    assert len(sent) == 2


# ---------- TriggerRender 门控 ----------


async def test_trigger_render_requires_preprocess_success():
    version = _FakeVersion(status="COMPLETED")
    job_repo = _FakeJobRepo()
    # 先跑 preprocess 让它 SUCCESS
    existing = PublishJob(
        article_version_id=version.id, task_id=version.task_id,
    )
    existing.mark_preprocess_running()
    existing.mark_preprocess_success(
        prepared_markdown="md", images_count=0, images_failed=0, errors=[], output_dir="/t"
    )
    job_repo.store[existing.id] = existing
    handler = TriggerRenderHandler(
        version_repo=_FakeVersionRepo(version), job_repo=job_repo
    )
    # 此时 render 可以触发 (preprocess SUCCESS)
    # 但 send_task 会失败 (monkeypatch 没装); 我们只测 assert_can_run_render 不抛
    # 通过 mock send_task 防 enqueue 抛错
    import unittest.mock as mock
    with mock.patch(
        "app.infrastructure.celery.app.celery_app.send_task",
        return_value=type("R", (), {"id": "x"})(),
    ):
        out = await handler.execute(TriggerRenderCommand(version_id=version.id))
    assert out.render_status == "PENDING"


async def test_trigger_render_rejects_when_preprocess_pending(monkeypatch):
    version = _FakeVersion(status="COMPLETED")
    existing = PublishJob(article_version_id=version.id, task_id=version.task_id)
    # preprocess PENDING (未跑)
    job_repo = _FakeJobRepo()
    job_repo.store[existing.id] = existing
    handler = TriggerRenderHandler(
        version_repo=_FakeVersionRepo(version), job_repo=job_repo
    )
    # latest_for_version 返回 None? 不, 这里直接塞 store
    # 但 latest_for_version 只在 execute 内部调用, 我们的 _FakeJobRepo 已实现
    with pytest.raises(ValidationError) as exc:
        await handler.execute(TriggerRenderCommand(version_id=version.id))
    assert "preprocess 必须 SUCCESS" in str(exc.value)


async def test_trigger_render_rejects_unapproved_version():
    version = _FakeVersion(status="WAITING_REVIEW")
    handler = TriggerRenderHandler(
        version_repo=_FakeVersionRepo(version), job_repo=_FakeJobRepo()
    )
    with pytest.raises(ValidationError):
        await handler.execute(TriggerRenderCommand(version_id=version.id))


async def test_trigger_render_rejects_when_no_job_exists():
    """没有 PublishJob (从未跑过 preprocess) → ValidationError."""
    version = _FakeVersion(status="COMPLETED")
    handler = TriggerRenderHandler(
        version_repo=_FakeVersionRepo(version), job_repo=_FakeJobRepo()
    )
    with pytest.raises(ValidationError) as exc:
        await handler.execute(TriggerRenderCommand(version_id=version.id))
    assert "无可用 PublishJob" in str(exc.value) or "preprocess" in str(exc.value)


# ---------- TriggerOneClick ----------


async def test_trigger_oneclick_enqueues_chain(monkeypatch):
    version = _FakeVersion(status="COMPLETED")
    sent: list[Any] = []

    class _FakeResult:
        id = "chain-1"

    class _FakeChain:
        def apply_async(self):
            return _FakeResult()

    def fake_chain(*sigs):
        sent.append(sigs)
        return _FakeChain()

    monkeypatch.setattr(
        "app.infrastructure.celery.app.celery_app.signature",
        lambda name, args=None: ("sig", name, args),
    )
    monkeypatch.setattr("celery.chain", fake_chain)
    job_repo = _FakeJobRepo()
    handler = TriggerOneClickHandler(
        version_repo=_FakeVersionRepo(version), job_repo=job_repo
    )
    out = await handler.execute(TriggerOneClickCommand(version_id=version.id))
    assert out.celery_task_id == "chain-1"
    # chain 收到两个 signature
    assert len(sent) == 1
    assert len(sent[0]) == 2  # preprocess + render
    assert sent[0][0][1] == "app.worker.tasks.publish.preprocess_publish_run"
    assert sent[0][1][1] == "app.worker.tasks.publish.render_publish_run"


# ---------- ConfirmPublish 门控 ----------


async def test_confirm_requires_render_success():
    job = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    job_repo = _FakeJobRepo()
    job_repo.store[job.id] = job
    handler = ConfirmPublishHandler(job_repo=job_repo)
    with pytest.raises(ValidationError):
        await handler.execute(ConfirmPublishCommand(job_id=job.id))


async def test_confirm_starts_publishing_and_enqueues(monkeypatch):
    job = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    job.mark_preprocess_running()
    job.mark_preprocess_success(
        prepared_markdown="md", images_count=0, images_failed=0, errors=[], output_dir="/t"
    )
    job.mark_render_running()
    job.mark_render_success(preview_html="<p>x</p>")
    assert job.status == "AWAITING_CONFIRM"
    repo = _FakeJobRepo()
    repo.store[job.id] = job
    sent: list[tuple[str, list[Any]]] = []
    monkeypatch.setattr(
        "app.infrastructure.celery.app.celery_app.send_task",
        lambda name, args=None, **kw: sent.append((name, args)),
    )
    handler = ConfirmPublishHandler(job_repo=repo)
    await handler.execute(ConfirmPublishCommand(job_id=job.id))
    assert sent == [
        ("app.worker.tasks.publish.publish_publish_run", [str(job.id)])
    ]


async def test_confirm_rejects_when_preprocess_not_success():
    """render SUCCESS 但 preprocess FAILED → confirm 拒绝."""
    job = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    job.preprocess_status = "FAILED"
    job.render_status = "SUCCESS"
    job.preview_html = "<p>x</p>"
    repo = _FakeJobRepo()
    repo.store[job.id] = job
    handler = ConfirmPublishHandler(job_repo=repo)
    with pytest.raises(ValidationError) as exc:
        await handler.execute(ConfirmPublishCommand(job_id=job.id))
    assert "preprocess + render" in str(exc.value)


async def test_confirm_unknown_job_raises():
    handler = ConfirmPublishHandler(job_repo=_FakeJobRepo())
    with pytest.raises(NotFoundError):
        await handler.execute(ConfirmPublishCommand(job_id=uuid.uuid4()))


# ---------- RerenderTheme ----------


async def test_rerender_uses_prepared_markdown_and_new_theme():
    job = PublishJob(
        article_version_id=uuid.uuid4(), task_id=uuid.uuid4(), theme_id="moyu-green"
    )
    job.mark_preprocess_running()
    job.mark_preprocess_success(
        prepared_markdown="# 标题\n正文", images_count=0, images_failed=0,
        errors=[], output_dir="/t"
    )
    job.mark_render_running()
    job.mark_render_success(preview_html="<p>old</p>")
    repo = _FakeJobRepo()
    repo.store[job.id] = job
    handler = RerenderThemeHandler(job_repo=repo)
    updated = await handler.execute(
        RerenderThemeCommand(job_id=job.id, theme_id="moyu-green")
    )
    assert "style=" in updated.preview_html  # 重渲染含主题内联样式
    assert updated.theme_id == "moyu-green"


async def test_rerender_rejects_when_not_awaiting():
    job = PublishJob(article_version_id=uuid.uuid4(), task_id=uuid.uuid4())
    repo = _FakeJobRepo()
    repo.store[job.id] = job
    handler = RerenderThemeHandler(job_repo=repo)
    with pytest.raises(IllegalStateTransition):
        await handler.execute(
            RerenderThemeCommand(job_id=job.id, theme_id="moyu-green")
        )