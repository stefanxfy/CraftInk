"""Publish commands — 三阶段流水线 (2026-08-01 拆分).

- TriggerPreprocess: 启动/重跑 preprocess 子阶段 (mermaid→PNG)
- TriggerRender:     启动/重跑 render 子阶段 (主题渲染), 前置: preprocess SUCCESS
- ConfirmPublish:    render SUCCESS → 触发 publish 子阶段
- TriggerOneClick:   一键 preprocess → render 串行 (不发布)
- RerenderTheme:     AWAITING_CONFIRM 下切主题, 同步重渲染 (确定性, 秒出; 不碰美化)
- Beautify:          AWAITING_CONFIRM 内 LLM 美化标注, 异步

仿 ``application/commands/request_rework.py`` (command + celery send_task)。

每个 handler 创建/重做 job 时复用同一 PublishJob(按 article_version_id latest_for_version
取); 不每次新建。强依赖门控由 domain assert_can_run_* 保证。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from loguru import logger

from app.adapters.publishing.render.theme_renderer import render_markdown_to_wechat_html
from app.domain.publishing.publish_job import PublishJob
from app.domain.shared.errors import IllegalStateTransition, NotFoundError, ValidationError


# ============== TriggerPreprocess ==============
@dataclass
class TriggerPreprocessCommand:
    version_id: uuid.UUID
    theme_id: str = "moyu-green"  # preprocess 不消费, 但任务创建时写入 (后续 render 用)


class TriggerPreprocessHandler:
    """启动/重跑 preprocess 子阶段 (mermaid→PNG).

    允许任意状态重跑 (can_run_preprocess 唯一限制: preprocess_status != RUNNING).
    重跑时 domain 会自动 reset render/publish 状态与产物。
    """

    def __init__(self, *, version_repo, job_repo) -> None:
        self._version_repo = version_repo
        self._job_repo = job_repo

    async def execute(self, cmd: TriggerPreprocessCommand) -> PublishJob:
        version = await self._version_repo.get(cmd.version_id)
        if version is None:
            raise NotFoundError(f"article version {cmd.version_id} not found")
        # F3 门控: 只有审核通过 (version COMPLETED) 才能发布
        if version.status != "COMPLETED":
            raise ValidationError(
                "文章未审核通过, 不能发布 (需先人工审核 approve)",
                details={"version_status": version.status},
            )
        # 复用已有 job (latest_for_version) 或新建
        job = await self._job_repo.latest_for_version(version.id)
        if job is None:
            job = PublishJob(
                article_version_id=version.id,
                task_id=version.task_id,
                theme_id=cmd.theme_id,
                started_at=datetime.now(timezone.utc),
            )
            await self._job_repo.add(job)
        # can_run_preprocess() = preprocess_status != RUNNING
        if not job.can_run_preprocess():
            raise ValidationError(
                "preprocess 正在跑, 请等待",
                details={"preprocess_status": job.preprocess_status},
            )
        try:
            from app.infrastructure.celery.app import celery_app

            result = celery_app.send_task(
                "app.worker.tasks.publish.preprocess_publish_run",
                args=[str(job.id)],
            )
            if result and result.id:
                job.celery_task_id = result.id
                await self._job_repo.update(job)
        except Exception as exc:  # noqa: BLE001
            logger.warning("preprocess send_task failed job={}: {}", job.id, exc)
            job.mark_preprocess_failed(code="ENQUEUE_FAILED", message=str(exc)[:500])
            await self._job_repo.update(job)
        return job


# ============== TriggerRender ==============
@dataclass
class TriggerRenderCommand:
    version_id: uuid.UUID
    theme_id: str = "moyu-green"
    cover_src: str | None = None


class TriggerRenderHandler:
    """启动/重跑 render 子阶段 (主题渲染). 前置: preprocess SUCCESS.

    重跑时 domain mark_render_running 会自动 reset publish 状态与产物。
    """

    def __init__(self, *, version_repo, job_repo) -> None:
        self._version_repo = version_repo
        self._job_repo = job_repo

    async def execute(self, cmd: TriggerRenderCommand) -> PublishJob:
        version = await self._version_repo.get(cmd.version_id)
        if version is None:
            raise NotFoundError(f"article version {cmd.version_id} not found")
        if version.status != "COMPLETED":
            raise ValidationError(
                "文章未审核通过, 不能发布 (需先人工审核 approve)",
                details={"version_status": version.status},
            )
        job = await self._job_repo.latest_for_version(version.id)
        if job is None:
            raise ValidationError(
                "无可用 PublishJob, 请先跑 preprocess",
                details={"version_id": str(version.id)},
            )
        # 更新主题 (若改了)
        if cmd.theme_id != job.theme_id:
            job.theme_id = cmd.theme_id
            await self._job_repo.update(job)
        # 强依赖门控
        job.assert_can_run_render()
        try:
            from app.infrastructure.celery.app import celery_app

            result = celery_app.send_task(
                "app.worker.tasks.publish.render_publish_run",
                args=[str(job.id)],
            )
            if result and result.id:
                job.celery_task_id = result.id
                await self._job_repo.update(job)
        except Exception as exc:  # noqa: BLE001
            logger.warning("render send_task failed job={}: {}", job.id, exc)
            job.mark_render_failed(code="ENQUEUE_FAILED", message=str(exc)[:500])
            await self._job_repo.update(job)
        return job


# ============== TriggerOneClick ==============
@dataclass
class TriggerOneClickCommand:
    version_id: uuid.UUID
    theme_id: str = "moyu-green"
    cover_src: str | None = None


class TriggerOneClickHandler:
    """一键 preprocess → render 串行 (不发布).

    实现: 先 send_task(preprocess), preprocess 完成后由 worker 内部串行触发 render?
    不 —— 这要求 worker 内 await 跨任务, 容易断链。
    简化方案: 命令层 send_task 两个, 但用 chain 让第二个在前一个 SUCCESS 时触发。
    这里用 celery chain (immutable signature) 串接。
    """

    def __init__(self, *, version_repo, job_repo) -> None:
        self._version_repo = version_repo
        self._job_repo = job_repo

    async def execute(self, cmd: TriggerOneClickCommand) -> PublishJob:
        version = await self._version_repo.get(cmd.version_id)
        if version is None:
            raise NotFoundError(f"article version {cmd.version_id} not found")
        if version.status != "COMPLETED":
            raise ValidationError(
                "文章未审核通过, 不能发布 (需先人工审核 approve)",
                details={"version_status": version.status},
            )
        job = await self._job_repo.latest_for_version(version.id)
        if job is None:
            job = PublishJob(
                article_version_id=version.id,
                task_id=version.task_id,
                theme_id=cmd.theme_id,
                started_at=datetime.now(timezone.utc),
            )
            await self._job_repo.add(job)
        # preprocess 必须在 RUNNING/FAILED/SUCCESS 任意非 RUNNING 状态可触发
        if not job.can_run_preprocess():
            raise ValidationError(
                "preprocess 正在跑, 请等待",
                details={"preprocess_status": job.preprocess_status},
            )
        # 更新主题
        if cmd.theme_id != job.theme_id:
            job.theme_id = cmd.theme_id
            await self._job_repo.update(job)
        try:
            from app.infrastructure.celery.app import celery_app
            from celery import chain

            # chain(preprocess → render). render 会自动校验 preprocess SUCCESS,
            # 若 preprocess FAILED, render 自己 mark_render_failed(PREREQUISITE_NOT_SUCCESS).
            sig_preprocess = celery_app.signature(
                "app.worker.tasks.publish.preprocess_publish_run",
                args=[str(job.id)],
            )
            sig_render = celery_app.signature(
                "app.worker.tasks.publish.render_publish_run",
                args=[str(job.id)],
            )
            result = chain(sig_preprocess, sig_render).apply_async()
            if result and result.id:
                job.celery_task_id = result.id
                await self._job_repo.update(job)
        except Exception as exc:  # noqa: BLE001
            logger.warning("oneclick send_task failed job={}: {}", job.id, exc)
            job.mark_preprocess_failed(code="ENQUEUE_FAILED", message=str(exc)[:500])
            await self._job_repo.update(job)
        return job


# ============== ConfirmPublish ==============
@dataclass
class ConfirmPublishCommand:
    job_id: uuid.UUID


class ConfirmPublishHandler:
    """render SUCCESS → 用户点发布 → 触发 publish 子阶段.

    前置门控: preprocess + render 都 SUCCESS (domain assert_can_run_publish).
    """

    def __init__(self, *, job_repo) -> None:
        self._job_repo = job_repo

    async def execute(self, cmd: ConfirmPublishCommand) -> PublishJob:
        job = await self._job_repo.get(cmd.job_id)
        if job is None:
            raise NotFoundError(f"publish job {cmd.job_id} not found")
        job.assert_can_run_publish()
        # mark_publish_running 由 worker 自己做 (并发保护; 命令层只 send_task)
        try:
            from app.infrastructure.celery.app import celery_app

            result = celery_app.send_task(
                "app.worker.tasks.publish.publish_publish_run",
                args=[str(job.id)],
            )
            if result and result.id:
                job.celery_task_id = result.id
                await self._job_repo.update(job)
        except Exception as exc:  # noqa: BLE001
            logger.warning("publish send_task failed job={}: {}", job.id, exc)
            job.mark_publish_failed(code="ENQUEUE_FAILED", message=str(exc)[:500])
            await self._job_repo.update(job)
        return job


# ============== RerenderTheme (切主题, 同步重渲染) ==============
@dataclass
class RerenderThemeCommand:
    job_id: uuid.UUID
    theme_id: str


class RerenderThemeHandler:
    """AWAITING_CONFIRM 下切主题: ``prepared_markdown`` + 新主题重渲染 (确定性, 秒出).

    不碰 LLM 美化标注 (design §4.2 ①层 —— 切主题只重跑主题渲染, 复用标注)。
    """

    def __init__(self, *, job_repo) -> None:
        self._job_repo = job_repo

    async def execute(self, cmd: RerenderThemeCommand) -> PublishJob:
        job = await self._job_repo.get(cmd.job_id)
        if job is None:
            raise NotFoundError(f"publish job {cmd.job_id} not found")
        if job.status != "AWAITING_CONFIRM":
            raise IllegalStateTransition(
                f"rerender only allowed in AWAITING_CONFIRM (got {job.status})",
                details={"status": job.status},
            )
        if not job.prepared_markdown:
            raise ValidationError("无 prepared_markdown, 无法重渲染")
        new_html = render_markdown_to_wechat_html(
            job.prepared_markdown, cmd.theme_id, job.beautify_annotations
        )
        job.rerender_preview(preview_html=new_html, theme_id=cmd.theme_id)
        await self._job_repo.update(job)
        return job


# ============== Beautify (LLM 美化, 异步) ==============
@dataclass
class BeautifyCommand:
    job_id: uuid.UUID
    provider_id: uuid.UUID | None = None
    enable_thinking: bool | None = None


class BeautifyHandler:
    """触发 LLM 美化 (AWAITING_CONFIRM 内异步跑, 状态不变). 可选模型 + 思考."""

    def __init__(self, *, job_repo) -> None:
        self._job_repo = job_repo

    async def execute(self, cmd: BeautifyCommand) -> PublishJob:
        import json

        job = await self._job_repo.get(cmd.job_id)
        if job is None:
            raise NotFoundError(f"publish job {cmd.job_id} not found")
        if job.status != "AWAITING_CONFIRM":
            raise IllegalStateTransition(
                f"beautify only allowed in AWAITING_CONFIRM (got {job.status})",
                details={"status": job.status},
            )
        try:
            from app.infrastructure.celery.app import celery_app

            celery_app.send_task(
                "app.worker.tasks.publish.beautify_publish_run",
                args=[
                    str(job.id),
                    json.dumps(str(cmd.provider_id) if cmd.provider_id else None),
                    json.dumps(cmd.enable_thinking),
                ],
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("beautify send_task failed job={}: {}", job.id, exc)
        return job


# ============== 向后兼容 shim ==============
# 旧 tests/route 调用 StartPublishRender / RerenderTheme / ConfirmPublish / Beautify.
# StartPublishRender 已被 TriggerRender 取代 (语义: 仅 render, 不再含 preprocess).
# 其他三个名字不变, 已重写到新 domain 表面. 留 StartPublishRender 别名:
StartPublishRenderCommand = TriggerRenderCommand  # type: ignore[misc, assignment]


class StartPublishRenderHandler:  # type: ignore[no-redef]
    """向后兼容 shim — 旧测试可能还在 import. 行为等同 TriggerRenderHandler."""

    def __init__(self, *, version_repo, job_repo) -> None:
        self._delegate = TriggerRenderHandler(version_repo=version_repo, job_repo=job_repo)

    async def execute(self, cmd: TriggerRenderCommand) -> PublishJob:  # type: ignore[override]
        return await self._delegate.execute(cmd)