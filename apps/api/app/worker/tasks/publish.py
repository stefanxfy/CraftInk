"""Publish Celery tasks — 三阶段流水线 (2026-08-01 拆分).

阶段一 (preprocess): 拼 MD → mermaid→PNG → preprocess SUCCESS + PUBLISH_PREPROCESS_DONE.
阶段二 (render):     主题渲染 MD → HTML → render SUCCESS + PUBLISH_RENDERED.
阶段三 (publish):    换 token + 图片迁移 + draft/add → publish SUCCESS + PUBLISH_DONE
  (失败 → FAILED + PUBLISH_FAILED).
beautify (Phase 4):  主题无关 LLM 美化标注 → 重渲染 preview_html (状态不变).

仿 ``diagnose_style.py``: sync 入口 ``asyncio.run`` (celery prefork 无 loop),
``async with transaction()`` 包事务, 失败不 raise (返回 FAILED), 事件 best-effort
publish (commit 后)。事件挂 ``task_id`` 的 WS 流 (task COMPLETED 后 WS 仍连,
design §7.3)。
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any

from loguru import logger

from app.infrastructure.celery.app import celery_app


def _extract_h1_title(html: str | None) -> str | None:
    """从渲染后的 HTML 里抽第一个 ``<h1>`` 的纯文本。

    微信公众号 ``draft/add`` 的 title 应该是**正文里的标题**,不是任务
    topic 的副本 (ArticleVersion.title = task.topic, 与正文无关)。
    用户反馈 (2026-08-01): 之前传 version.title, 一律显示任务 topic;
    正确做法 = 从 ``preview_html`` 第一个 ``<h1>`` 取。

    找不到 ``<h1>`` 时返回 None, 调用方 fallback 到 version.title。
    """
    if not html:
        return None
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return None
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:  # noqa: BLE001 — 解析失败不阻塞 publish
        return None
    h1 = soup.find("h1")
    if h1 is None:
        return None
    text = h1.get_text(strip=True)
    return text or None


async def _publish_event(
    *, task_id: uuid.UUID, job_id: uuid.UUID, type_: str, payload: dict[str, Any]
) -> bool:
    """best-effort 发 PUBLISH_* 事件 (挂 task WS 流). 仿 _publish_diagnosis_completed."""
    from app.adapters.events.envelope import build_envelope
    from app.adapters.events.event_store import SQLEventStore
    from app.infrastructure.db.session import transaction
    from app.infrastructure.events.publish import publish_task_event

    try:
        async with transaction() as session:
            await publish_task_event(
                build_envelope(
                    type_=type_,
                    task_id=task_id,
                    run_id=None,  # PublishJob 不属于 ArticleRun
                    sequence=0,  # EventStore.append 覆盖
                    payload={**payload, "publish_job_id": str(job_id)},
                ),
                event_store=SQLEventStore(session),
            )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("publish event failed job={}: {}", job_id, exc)
        return False


# ============== 阶段一: preprocess ==============
@celery_app.task(
    name="app.worker.tasks.publish.preprocess_publish_run",
    bind=True,
    max_retries=0,
)
def preprocess_publish_run(self, job_id: str) -> dict[str, Any]:
    """预处理: mermaid → PNG, 记 images_count/errors/output_dir."""
    try:
        return asyncio.run(_run_preprocess(job_id))
    except Exception as exc:  # noqa: BLE001
        logger.exception("preprocess_publish_run failed job={}: {}", job_id, exc)
        return {"job_id": job_id, "status": "FAILED", "error": str(exc)}


async def _run_preprocess(job_id: str) -> dict[str, Any]:
    from app.adapters.persistence.paragraph_repository import ParagraphRepositoryImpl
    from app.adapters.persistence.publish_job_repository import PublishJobRepositoryImpl
    from app.adapters.persistence.task_repository import ArticleVersionRepositoryImpl
    from app.adapters.publishing.render.mermaid import render_mermaid_blocks_extended
    from app.infrastructure.db.session import transaction
    from app.infrastructure.local_workspace import article_image_dir

    jid = uuid.UUID(job_id)
    task_id: uuid.UUID | None = None
    images_count = 0
    images_failed = 0
    error_count = 0
    out_dir_str: str | None = None
    async with transaction() as session:
        job_repo = PublishJobRepositoryImpl(session)
        job = await job_repo.get(jid)
        if job is None:
            return {"job_id": job_id, "status": "FAILED", "error": "job not found"}
        task_id = job.task_id
        version = await ArticleVersionRepositoryImpl(session).get(job.article_version_id)
        if version is None:
            job.mark_preprocess_failed(code="VERSION_NOT_FOUND", message="version not found")
            await job_repo.update(job)
            return {"job_id": job_id, "status": "FAILED", "error": "version not found"}

        job.mark_preprocess_running()
        await job_repo.update(job)
        # 单独 commit 让 status=RUNNING 持久化, 不被后续异常一起回滚
        await session.commit()

    # commit 后发 PUBLISH_PREPROCESS_STARTED 事件
    await _publish_event(
        task_id=task_id,
        job_id=jid,
        type_="PUBLISH_PREPROCESS_STARTED",
        payload={"status": "RUNNING", "article_version_id": str(job.article_version_id)},
    )

    # 第二段事务: 实际渲染
    prepared_md: str | None = None
    errors: list[dict[str, Any]] = []
    img_dir: Any = None
    try:
        async with transaction() as session:
            job_repo = PublishJobRepositoryImpl(session)
            job = await job_repo.get(jid)
            if job is None:
                return {"job_id": job_id, "status": "FAILED", "error": "job vanished"}
            version = await ArticleVersionRepositoryImpl(session).get(job.article_version_id)
            if version is None:
                job.mark_preprocess_failed(code="VERSION_NOT_FOUND", message="version not found")
                await job_repo.update(job)
                return {"job_id": job_id, "status": "FAILED", "error": "version not found"}

            paragraphs = await ParagraphRepositoryImpl(session).list_for_version(version.id)
            md = "\n\n".join(p.content_md for p in paragraphs if p.content_md)
            img_dir = article_image_dir(str(version.task_id), str(version.id))
            md, pngs, errors = render_mermaid_blocks_extended(md, img_dir)
            prepared_md = md
            images_count = len(pngs)
            images_failed = len(errors)
            out_dir_str = str(img_dir)

            job.mark_preprocess_success(
                prepared_markdown=md,
                images_count=images_count,
                images_failed=images_failed,
                errors=errors,
                output_dir=out_dir_str or "",
            )
            await job_repo.update(job)
    except Exception as exc:  # noqa: BLE001
        logger.exception("preprocess core failed job={}: {}", jid, exc)
        # 单独事务标 FAILED
        async with transaction() as session:
            job_repo = PublishJobRepositoryImpl(session)
            job = await job_repo.get(jid)
            if job is not None:
                job.mark_preprocess_failed(code="PREPROCESS_ERROR", message=str(exc)[:500])
                await job_repo.update(job)
        await _publish_event(
            task_id=task_id, job_id=jid,
            type_="PUBLISH_PREPROCESS_FAILED",
            payload={"status": "FAILED", "error": str(exc)[:300]},
        )
        return {"job_id": job_id, "status": "FAILED", "error": str(exc)}

    # commit 后发 PUBLISH_PREPROCESS_DONE (best-effort)
    error_count = images_failed
    await _publish_event(
        task_id=task_id,
        job_id=jid,
        type_="PUBLISH_PREPROCESS_DONE",
        payload={
            "status": "SUCCESS",
            "images_count": images_count,
            "images_failed": images_failed,
            "error_count": error_count,
            "output_dir": out_dir_str,
            "article_version_id": str(job.article_version_id),
        },
    )
    return {
        "job_id": job_id,
        "status": "SUCCESS",
        "images_count": images_count,
        "images_failed": images_failed,
    }


# ============== 阶段二: render ==============
@celery_app.task(
    name="app.worker.tasks.publish.render_publish_run",
    bind=True,
    max_retries=0,
)
def render_publish_run(self, job_id: str) -> dict[str, Any]:
    """阶段二: 主题渲染 (job.prepared_markdown → preview_html) → AWAITING_CONFIRM."""
    try:
        return asyncio.run(_run_render(job_id))
    except Exception as exc:  # noqa: BLE001
        logger.exception("render_publish_run failed job={}: {}", job_id, exc)
        return {"job_id": job_id, "status": "FAILED", "error": str(exc)}


async def _run_render(job_id: str) -> dict[str, Any]:
    from app.adapters.persistence.publish_job_repository import PublishJobRepositoryImpl
    from app.adapters.publishing.render.theme_renderer import render_markdown_to_wechat_html
    from app.infrastructure.db.session import transaction

    jid = uuid.UUID(job_id)
    task_id: uuid.UUID | None = None
    job_status = "FAILED"
    error_msg: str | None = None
    async with transaction() as session:
        job_repo = PublishJobRepositoryImpl(session)
        job = await job_repo.get(jid)
        if job is None:
            return {"job_id": job_id, "status": "FAILED", "error": "job not found"}
        task_id = job.task_id
        # 强依赖门控: preprocess 必须 SUCCESS
        if job.preprocess_status != "SUCCESS":
            job.mark_render_failed(
                code="PREPROCESS_NOT_SUCCESS",
                message=f"render 前置: preprocess 必须 SUCCESS (got {job.preprocess_status})",
            )
            await job_repo.update(job)
            job_status = job.status
            error_msg = job.error_message
            await _publish_event(
                task_id=task_id, job_id=jid,
                type_="PUBLISH_FAILED",
                payload={"status": job_status, "phase": "render", "error": error_msg,
                         "article_version_id": str(job.article_version_id)},
            )
            return {"job_id": job_id, "status": job_status, "error": error_msg}
        if not job.prepared_markdown:
            job.mark_render_failed(code="NO_PREPARED_MD", message="prepared_markdown 缺失, 请先重跑 preprocess")
            await job_repo.update(job)
            return {"job_id": job_id, "status": "FAILED", "error": "no prepared_markdown"}

        job.mark_render_running()
        await job_repo.update(job)
        # commit 让 RUNNING 可见
        await session.commit()

    # 第二段事务: 主题渲染
    html: str | None = None
    theme_used = ""
    try:
        async with transaction() as session:
            job_repo = PublishJobRepositoryImpl(session)
            job = await job_repo.get(jid)
            if job is None:
                return {"job_id": job_id, "status": "FAILED", "error": "job vanished"}
            theme_used = job.theme_id
            html = render_markdown_to_wechat_html(
                job.prepared_markdown or "", theme_used, job.beautify_annotations
            )
            job.mark_render_success(preview_html=html, theme_id=theme_used)
            await job_repo.update(job)
            job_status = job.status
    except Exception as exc:  # noqa: BLE001
        logger.exception("render core failed job={}: {}", jid, exc)
        async with transaction() as session:
            job_repo = PublishJobRepositoryImpl(session)
            job = await job_repo.get(jid)
            if job is not None:
                job.mark_render_failed(code="RENDER_ERROR", message=str(exc)[:500])
                await job_repo.update(job)
                job_status = job.status
                error_msg = job.error_message
        await _publish_event(
            task_id=task_id, job_id=jid,
            type_="PUBLISH_FAILED",
            payload={"status": job_status, "phase": "render", "error": str(exc)[:300],
                     "article_version_id": str(job.article_version_id)},
        )
        return {"job_id": job_id, "status": job_status, "error": error_msg}

    # commit 后发 PUBLISH_RENDERED (best-effort)
    await _publish_event(
        task_id=task_id,
        job_id=jid,
        type_="PUBLISH_RENDERED",
        payload={
            "status": job_status,
            "theme_id": theme_used,
            "article_version_id": str(job.article_version_id),
        },
    )
    return {"job_id": job_id, "status": job_status, "theme_id": theme_used}


# ============== 阶段三: publish ==============
@celery_app.task(
    name="app.worker.tasks.publish.publish_publish_run",
    bind=True,
    max_retries=0,
)
def publish_publish_run(self, job_id: str) -> dict[str, Any]:
    """阶段三: 发布到微信 (token + 图片迁移 + draft) → PUBLISHED."""
    try:
        return asyncio.run(_run_publish(job_id))
    except Exception as exc:  # noqa: BLE001
        logger.exception("publish_publish_run failed job={}: {}", job_id, exc)
        return {"job_id": job_id, "status": "FAILED", "error": str(exc)}


async def _run_publish(job_id: str) -> dict[str, Any]:
    from app.adapters.persistence.platform_credential_repository import (
        PlatformCredentialRepositoryImpl,
    )
    from app.adapters.persistence.publish_job_repository import PublishJobRepositoryImpl
    from app.adapters.persistence.task_repository import ArticleVersionRepositoryImpl
    from app.adapters.publishing.factory import PublisherFactory
    from app.application.ports.publisher import PublishRequest
    from app.infrastructure.db.session import transaction

    jid = uuid.UUID(job_id)
    task_id: uuid.UUID | None = None
    job_status = "FAILED"
    media_id: str | None = None
    error_msg: str | None = None
    async with transaction() as session:
        job_repo = PublishJobRepositoryImpl(session)
        job = await job_repo.get(jid)
        if job is None:
            return {"job_id": job_id, "status": "FAILED", "error": "job not found"}
        task_id = job.task_id
        # 强依赖门控: preprocess + render 都必须 SUCCESS
        if job.preprocess_status != "SUCCESS" or job.render_status != "SUCCESS":
            job.mark_publish_failed(
                code="PREREQUISITE_NOT_SUCCESS",
                message=(
                    f"publish 前置: preprocess=SUCCESS + render=SUCCESS "
                    f"(got preprocess={job.preprocess_status}, render={job.render_status})"
                ),
            )
            await job_repo.update(job)
            job_status = job.status
            error_msg = job.error_message
            logger.warning(
                "publish 前置门控失败 job={}: preprocess={} render={}",
                jid, job.preprocess_status, job.render_status,
            )
        else:
            cred = await PlatformCredentialRepositoryImpl(session).get_by_platform(job.platform)
            if cred is None:
                job.mark_publish_failed(
                    code="NO_CREDENTIAL",
                    message=f"无 {job.platform} 凭据, 请先在设置页配置",
                )
                await job_repo.update(job)
                job_status, error_msg = job.status, job.error_message
                logger.warning("publish 无凭据 job={}: platform={}", jid, job.platform)
            else:
                version = await ArticleVersionRepositoryImpl(session).get(job.article_version_id)
                # 标题优先从 preview_html 第一个 <h1> 抽; 找不到 fallback 到 version.title。
                # 旧行为: 永远传 version.title (= task.topic 的副本), 用户反馈 "标题不对"。
                h1_title = _extract_h1_title(job.preview_html)
                title = h1_title or (version.title if version else None) or "未命名"
                job.mark_publish_running()
                await job_repo.update(job)
                await session.commit()
                # 根因修复 (2026-08-01): 必须同步 job_status = RUNNING。旧代码漏了
                # 这行, job_status 保持初始值 "FAILED", 出事务后被下方
                # `if job_status == "FAILED"` 误判提前 return —— 而 DB 里
                # publish_status 已是 RUNNING, mark_publish_failed 从不执行, 前端
                # 永远卡"执行中"且刷新无效, celery 返回 FAILED+error=None (日志无异常)。
                job_status = job.status

    # 第二段: 实际发布 (无 await 事务; 让 token/draft 跨 await)
    # 失败分支 (前置门控/无凭据): 第一段已 mark_failed, error_msg 非空, 发事件 + return。
    # 正常分支: job_status=RUNNING, 跳过本块走第二段真实发布。
    if job_status == "FAILED":
        await _publish_event(
            task_id=task_id, job_id=jid,
            type_="PUBLISH_FAILED",
            payload={"status": job_status, "error": error_msg,
                     "article_version_id": str(job.article_version_id)},
        )
        return {"job_id": job_id, "status": job_status, "error": error_msg}

    # 重新 load (拿 RUNNING 状态 + 凭据)
    try:
        async with transaction() as session:
            job_repo = PublishJobRepositoryImpl(session)
            job = await job_repo.get(jid)
            if job is None:
                return {"job_id": job_id, "status": "FAILED", "error": "job vanished"}
            cred = await PlatformCredentialRepositoryImpl(session).get_by_platform(job.platform)
            if cred is None:
                job.mark_publish_failed(code="NO_CREDENTIAL", message="凭据在事务间被删")
                await job_repo.update(job)
                job_status = job.status
                error_msg = job.error_message
            else:
                publisher = PublisherFactory().build(
                    platform=cred.platform,
                    app_id=cred.app_id,
                    app_secret_ciphertext=cred.app_secret_ciphertext,
                )
                result = await publisher.publish(
                    PublishRequest(
                        article_id=job.article_version_id,
                        task_id=job.task_id,
                        # 标题已在前一段算好 (优先 <h1>, fallback version.title);
                        # 不要再 await 取一次 ArticleVersion, 旧代码就是这样冗余的。
                        title=title,
                        content_html=job.preview_html or "",
                        cover_src=job.cover_src,
                    )
                )
                job.mark_publish_success(media_id=result.media_id)
                job_status, media_id = job.status, job.media_id
                await job_repo.update(job)
    except Exception as exc:  # noqa: BLE001
        # 用 exception (非 warning): 打印完整 traceback, 便于排查换 token / 图片
        # 迁移 / draft/add 等真实失败原因。旧代码只 warning 一行消息, 排查困难。
        logger.exception("publish failed job={}: {}", jid, exc)
        async with transaction() as session:
            job_repo = PublishJobRepositoryImpl(session)
            job = await job_repo.get(jid)
            if job is not None:
                job.mark_publish_failed(code="PUBLISH_ERROR", message=str(exc)[:500])
                await job_repo.update(job)
                job_status, error_msg = job.status, job.error_message
        await _publish_event(
            task_id=task_id, job_id=jid,
            type_="PUBLISH_FAILED",
            payload={"status": job_status, "error": error_msg,
                     "article_version_id": str(job.article_version_id)},
        )
        return {"job_id": job_id, "status": job_status, "error": error_msg}

    # 成功路径 (mark_publish_success → job_status=PUBLISHED) 发 PUBLISH_DONE。
    # 失败路径 (前置门控/无凭据/except) 已在上方各自 return, 走不到这里。旧代码
    # 此处曾有一段 "job_status=FAILED 且 error_msg=None" 的兜底重写, 但它不可达:
    # 真正的 None 死锁根因是 else 分支漏赋 job_status (已在上方修复), 该兜底是
    # dead code, 删除以免误导后人。
    await _publish_event(
        task_id=task_id,
        job_id=jid,
        type_="PUBLISH_DONE",
        payload={
            "status": job_status,
            "media_id": media_id,
            "article_version_id": str(job.article_version_id),
        },
    )
    return {"job_id": job_id, "status": job_status, "media_id": media_id}


# ============== beautify (Phase 4 LLM 美化) ==============
@celery_app.task(
    name="app.worker.tasks.publish.beautify_publish_run",
    bind=True,
    max_retries=0,
)
def beautify_publish_run(
    self,
    job_id: str,
    provider_id_json: str = "null",
    enable_thinking_json: str = "null",
) -> dict[str, Any]:
    """Phase 4 可选 LLM 美化: MD → 主题无关标注 → 重渲染 preview_html.

    在 AWAITING_CONFIRM 内异步跑 (状态不变), 标注存 job.beautify_annotations,
    重渲染套下划线。复用 ``_resolve_provider`` (可选模型 + 思考)。
    """
    try:
        return asyncio.run(_run_beautify(job_id, provider_id_json, enable_thinking_json))
    except Exception as exc:  # noqa: BLE001
        logger.exception("beautify_publish_run failed job={}: {}", job_id, exc)
        return {"job_id": job_id, "status": "FAILED", "error": str(exc)}


async def _run_beautify(
    job_id: str, provider_id_json: str, enable_thinking_json: str
) -> dict[str, Any]:
    from app.adapters.persistence.publish_job_repository import PublishJobRepositoryImpl
    from app.adapters.persistence.task_repository import ArticleTaskRepositoryImpl
    from app.adapters.publishing.render.beautify_annotator import BeautifyAnnotator
    from app.adapters.publishing.render.theme_renderer import render_markdown_to_wechat_html
    from app.infrastructure.db.session import transaction
    from app.infrastructure.langgraph.draft_only import _resolve_provider
    from app.worker.tasks.diagnose_style import (
        _parse_optional_json_bool,
        _parse_optional_json_uuid,
    )

    jid = uuid.UUID(job_id)
    override_provider = _parse_optional_json_uuid(provider_id_json)
    override_thinking = _parse_optional_json_bool(enable_thinking_json)
    task_id: uuid.UUID | None = None
    keywords_count = 0
    async with transaction() as session:
        job_repo = PublishJobRepositoryImpl(session)
        job = await job_repo.get(jid)
        if job is None:
            return {"job_id": job_id, "status": "FAILED", "error": "job not found"}
        task_id = job.task_id
        # 顶层 status 仍是 AWAITING_CONFIRM (render SUCCESS 后顶层派生)
        if job.status != "AWAITING_CONFIRM":
            return {"job_id": job_id, "status": "FAILED", "error": f"job not AWAITING_CONFIRM ({job.status})"}
        if not job.prepared_markdown:
            return {"job_id": job_id, "status": "FAILED", "error": "no prepared_markdown"}

        task = await ArticleTaskRepositoryImpl(session).get(job.task_id)
        if task is None:
            return {"job_id": job_id, "status": "FAILED", "error": "task not found"}
        chat_model, adapter = await _resolve_provider(
            session,
            task,
            override_provider_id=override_provider,
            enable_thinking=override_thinking,
        )
        try:
            annotations = await BeautifyAnnotator(chat_model, adapter=adapter).annotate(
                job.prepared_markdown
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("beautify annotate failed job={}: {}", job.id, exc)
            return {"job_id": job_id, "status": "FAILED", "error": str(exc)[:300]}
        # 存主题无关标注 + 重渲染 preview_html (消费标注, 套当前主题下划线)
        job.beautify_annotations = annotations
        job.preview_html = render_markdown_to_wechat_html(
            job.prepared_markdown, job.theme_id, annotations
        )
        keywords_count = len(annotations.get("keywords", []))
        await job_repo.update(job)

    await _publish_event(
        task_id=task_id,
        job_id=jid,
        type_="PUBLISH_BEAUTIFIED",
        payload={"status": "AWAITING_CONFIRM", "keywords_count": keywords_count,
                 "article_version_id": str(job.article_version_id)},
    )
    return {"job_id": job_id, "status": "OK", "keywords_count": keywords_count}