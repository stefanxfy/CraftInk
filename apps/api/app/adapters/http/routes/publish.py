"""Publish HTTP routes — 发布到平台 (首发微信公众号).

仿 ``routes/web_search_providers.py`` + ``reviews.py``。路由写全路径 (router 不挂
prefix), 含文件端点 (serve 本地 mermaid PNG 给前端预览, design §6.1)。

三阶段 (2026-08-01):
  POST /tasks/{task_id}/article-versions/{version_id}/publish/preprocess  ← 新
  POST /tasks/{task_id}/article-versions/{version_id}/publish             ← 仅 render
  POST /publish/jobs/{job_id}/oneclick                                    ← 新
  POST /publish/jobs/{job_id}/re-render                                   ← 切主题
  POST /publish/jobs/{job_id}/confirm                                     ← 推平台
  POST /publish/jobs/{job_id}/beautify                                    ← LLM 美化
  GET  /publish/jobs/{job_id}                                             ← 单 job (含子阶段)
  GET  /tasks/{task_id}/article-versions/{version_id}/publish/jobs        ← 列表 (含子阶段)
  GET  /publish/themes                                                    ← 主题清单
  GET  /tasks/{task_id}/article-versions/{article_version_id}/publish/images/{name}  ← serve PNG

preview_html 返回前端时, 把相对 img src (``mermaid_NN.png``) 转成 *完整 API
URL* (``settings.public_api_base_url + /v1/tasks/{task_id}/article-versions/.../images/...``)
—— 必须带 origin, 浏览器才能从正确主机拉到本地图 (design 审查漏洞修复;
2026-08-01 补: 只拼 path 会让浏览器打到前端 origin → 404; 加 task_id 段对应
磁盘路径 ``~/.craftInk/articles/<task_id>/<article_version_id>/images/``)。
存储仍是相对文件名 (发布阶段 WechatPublisher 的 resolve 经 ``article_image_dir``
定位)。
"""
from __future__ import annotations

import uuid
from typing import Any, Optional

from bs4 import BeautifulSoup
from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.http.routes.platform_credentials import _ALLOWED_PLATFORMS
from app.adapters.persistence.publish_job_repository import PublishJobRepositoryImpl
from app.adapters.persistence.task_repository import ArticleVersionRepositoryImpl
from app.application.commands.publish import (
    BeautifyCommand,
    BeautifyHandler,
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
from app.adapters.publishing.render.theme_renderer import list_themes
from app.core.settings import get_settings
from app.domain.publishing.publish_job import PublishJob
from app.domain.shared.errors import NotFoundError
from app.infrastructure.db.session import get_session
from app.infrastructure.local_workspace import article_image_path

router = APIRouter()


class RenderBody(BaseModel):
    """POST /publish — 现仅触发 render 子阶段 (preprocess 已分离)."""
    platform: str = "wechat"
    theme_id: str = "moyu-green"
    cover_src: Optional[str] = None

    @field_validator("platform")
    @classmethod
    def _platform_ok(cls, v: str) -> str:
        if v not in _ALLOWED_PLATFORMS:
            raise ValueError(f"platform must be one of {sorted(_ALLOWED_PLATFORMS)}")
        return v


class PreprocessBody(BaseModel):
    """POST /publish/preprocess — 启动/重跑 preprocess (mermaid→PNG)."""
    theme_id: str = "moyu-green"  # 仅用于 job 初始化; preprocess 不消费


class OneClickBody(BaseModel):
    """POST /publish/jobs/{job_id}/oneclick — 一键 preprocess → render."""
    theme_id: str = "moyu-green"
    cover_src: Optional[str] = None


class RerenderBody(BaseModel):
    theme_id: str


def _preview_for_client(html: str, article_version_id: uuid.UUID, task_id: uuid.UUID) -> str:
    """相对 img src (mermaid_NN.png) → 完整 API URL, 供浏览器预览访问。

    必须拼出 *API origin* (settings.public_api_base_url), 不能只拼 ``/v1/...``:
    后端把 HTML 喂回浏览器后, 浏览器按 *前端* origin 解析 ``/v1/...`` 路径
    会打到 Next dev server 而不是 API, Next 又没 ``/v1`` rewrite → 404
    (publish preview 图裂 bug, 2026-08-01)。已带 ``://`` 或已是 absolute path
    的 src 不动 (CDN 图 / 已自带 origin 的内嵌图)。

    URL 模板含 task_id 段 — 与磁盘路径 ``<task_id>/<article_version_id>``
    对应 (2026-08-01 加层), 路径穿越防护靠 ``serve_publish_image`` 的 name
    校验 (这里只负责拼相对文件名 → API URL, 不做路径校验)。
    """
    base = get_settings().public_api_base_url.rstrip("/")
    soup = BeautifulSoup(html, "html.parser")
    for img in soup.find_all("img"):
        src = img.get("src", "")
        if src and "://" not in src and not src.startswith("/"):
            img["src"] = (
                f"{base}/v1/tasks/{task_id}/article-versions/{article_version_id}"
                f"/publish/images/{src}"
            )
    return str(soup)


def _job_to_dict(job: PublishJob) -> dict[str, Any]:
    """包含三阶段子状态 + 顶层派生 status. 前端三阶段面板靠这字段渲染."""
    preview = None
    if job.preview_html:
        preview = _preview_for_client(
            job.preview_html, job.article_version_id, job.task_id
        )
    return {
        "id": str(job.id),
        "article_version_id": str(job.article_version_id),
        "task_id": str(job.task_id),
        "platform": job.platform,
        "theme_id": job.theme_id,
        "status": job.status,  # 顶层派生
        "preview_html": preview,
        "media_id": job.media_id,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        # ---- preprocess 子阶段 (2026-08-01) ----
        "preprocess_status": job.preprocess_status,
        "preprocess_started_at": (
            job.preprocess_started_at.isoformat() if job.preprocess_started_at else None
        ),
        "preprocess_finished_at": (
            job.preprocess_finished_at.isoformat() if job.preprocess_finished_at else None
        ),
        "preprocess_images_count": job.preprocess_images_count,
        "preprocess_images_failed": job.preprocess_images_failed,
        "preprocess_errors": list(job.preprocess_errors),
        "preprocess_output_dir": job.preprocess_output_dir,
        "preprocess_error_code": job.preprocess_error_code,
        "preprocess_error_message": job.preprocess_error_message,
        # ---- render 子阶段 ----
        "render_status": job.render_status,
        "render_started_at": (
            job.render_started_at.isoformat() if job.render_started_at else None
        ),
        "render_finished_at": (
            job.render_finished_at.isoformat() if job.render_finished_at else None
        ),
        "render_error_code": job.render_error_code,
        "render_error_message": job.render_error_message,
        # ---- publish 子阶段 ----
        "publish_status": job.publish_status,
        "publish_started_at": (
            job.publish_started_at.isoformat() if job.publish_started_at else None
        ),
        "publish_finished_at": (
            job.publish_finished_at.isoformat() if job.publish_finished_at else None
        ),
        "publish_error_code": job.publish_error_code,
        "publish_error_message": job.publish_error_message,
    }


# ---------- 阶段一: preprocess ----------


@router.post("/tasks/{task_id}/article-versions/{version_id}/publish/preprocess")
async def trigger_preprocess(
    task_id: uuid.UUID,
    version_id: uuid.UUID,
    body: PreprocessBody,
    session: AsyncSession = Depends(get_session),
):
    """启动/重跑 preprocess (mermaid→PNG). 前端「执行预处理」按钮."""
    handler = TriggerPreprocessHandler(
        version_repo=ArticleVersionRepositoryImpl(session),
        job_repo=PublishJobRepositoryImpl(session),
    )
    job = await handler.execute(
        TriggerPreprocessCommand(version_id=version_id, theme_id=body.theme_id)
    )
    return {"data": _job_to_dict(job)}


# ---------- 阶段二: render (主路径, 一键 + 单独) ----------


@router.post("/tasks/{task_id}/article-versions/{version_id}/publish")
async def trigger_render(
    task_id: uuid.UUID,
    version_id: uuid.UUID,
    body: RenderBody,
    session: AsyncSession = Depends(get_session),
):
    """启动/重跑 render (主题渲染). 前置: preprocess SUCCESS.

    注: 路径沿用 ``/publish`` 但语义已切到 render-only (旧版同时含 mermaid
    + 主题渲染). 客户端应先调 ``/publish/preprocess`` 再调此 endpoint.
    """
    handler = TriggerRenderHandler(
        version_repo=ArticleVersionRepositoryImpl(session),
        job_repo=PublishJobRepositoryImpl(session),
    )
    job = await handler.execute(
        TriggerRenderCommand(
            version_id=version_id,
            theme_id=body.theme_id,
            cover_src=body.cover_src,
        )
    )
    return {"data": _job_to_dict(job)}


@router.post("/publish/jobs/{job_id}/oneclick")
async def oneclick_preprocess_render(
    job_id: uuid.UUID,
    body: OneClickBody,
    session: AsyncSession = Depends(get_session),
):
    """一键 preprocess → render (不发布). 命令层 celery chain 串行.

    注: 路径取 ``job_id`` 而非 version_id — 一键复用现有 job (latest_for_version).
    """
    job = await PublishJobRepositoryImpl(session).get(job_id)
    if job is None:
        raise NotFoundError(f"publish job {job_id} not found")
    handler = TriggerOneClickHandler(
        version_repo=ArticleVersionRepositoryImpl(session),
        job_repo=PublishJobRepositoryImpl(session),
    )
    out_job = await handler.execute(
        TriggerOneClickCommand(
            version_id=job.article_version_id,
            theme_id=body.theme_id,
            cover_src=body.cover_src,
        )
    )
    return {"data": _job_to_dict(out_job)}


@router.post("/publish/jobs/{job_id}/re-render")
async def rerender_theme(
    job_id: uuid.UUID, body: RerenderBody, session: AsyncSession = Depends(get_session)
):
    handler = RerenderThemeHandler(job_repo=PublishJobRepositoryImpl(session))
    job = await handler.execute(RerenderThemeCommand(job_id=job_id, theme_id=body.theme_id))
    return {"data": _job_to_dict(job)}


# ---------- 阶段三: publish ----------


@router.post("/publish/jobs/{job_id}/confirm")
async def confirm_publish(job_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    """render SUCCESS → 用户点确认 → 触发 publish. 前置: preprocess + render SUCCESS."""
    handler = ConfirmPublishHandler(job_repo=PublishJobRepositoryImpl(session))
    job = await handler.execute(ConfirmPublishCommand(job_id=job_id))
    return {"data": _job_to_dict(job)}


# ---------- beautify (Phase 4 LLM 美化) ----------


class BeautifyBody(BaseModel):
    provider_id: Optional[uuid.UUID] = None
    enable_thinking: Optional[bool] = None


@router.post("/publish/jobs/{job_id}/beautify")
async def beautify_publish(
    job_id: uuid.UUID, body: BeautifyBody, session: AsyncSession = Depends(get_session)
):
    handler = BeautifyHandler(job_repo=PublishJobRepositoryImpl(session))
    job = await handler.execute(
        BeautifyCommand(
            job_id=job_id,
            provider_id=body.provider_id,
            enable_thinking=body.enable_thinking,
        )
    )
    return {"data": _job_to_dict(job)}


# ---------- GET 单 job / 列表 ----------


@router.get("/publish/jobs/{job_id}")
async def get_publish_job(job_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    job = await PublishJobRepositoryImpl(session).get(job_id)
    if job is None:
        raise NotFoundError("publish job not found")
    return {"data": _job_to_dict(job)}


@router.get("/tasks/{task_id}/article-versions/{version_id}/publish/jobs")
async def list_publish_jobs(
    task_id: uuid.UUID,
    version_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
):
    """某 task 某 version 的发布 job 列表 (按 version 过滤, task_id 用于
    URL 模板统一: ``/tasks/{task_id}/article-versions/{version_id}/publish/jobs``)。

    task_id 当前不参与过滤逻辑 (list_for_version 只按 version_id), 但保留
    形参让路由前缀与 ``serve_publish_image`` / ``trigger_render`` 一致
    —— 前端拿到的 ``PublishJobDto.task_id`` 必须跟 URL 里的 task_id 匹配,
    否则 404 风险 (2026-08-01 路由统一)。
    """
    _ = task_id  # noqa: F841  当前 list_for_version 只按 version_id 过滤
    jobs = await PublishJobRepositoryImpl(session).list_for_version(version_id)
    return {"data": [_job_to_dict(j) for j in jobs]}


# ---------- 主题列表 ----------


@router.get("/publish/themes")
async def list_publish_themes():
    return {"data": list_themes()}


# ---------- 文件端点: serve 本地 mermaid PNG 给前端预览 ----------


@router.get("/tasks/{task_id}/article-versions/{article_version_id}/publish/images/{name}")
async def serve_publish_image(task_id: uuid.UUID, article_version_id: uuid.UUID, name: str):
    """serve ``~/.craftInk/articles/<task_id>/<article_version_id>/images/<name>`` 给前端预览。

    路径穿越防护: name 禁含 ``/`` ``\\`` ``..``。纯文件端点 (不查 DB)。发布阶段
    WechatPublisher 从同一本地文件读 bytes 上传微信 (不经过此端点)。
    """
    if "/" in name or "\\" in name or ".." in name:
        raise NotFoundError("invalid image name")
    img_path = article_image_path(str(article_version_id), name, str(task_id))
    if not img_path.is_file():
        raise NotFoundError("image not found")
    return FileResponse(path=str(img_path))