"""Article version HTTP routes (US1 / US5)."""
from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.session import get_session

from app.adapters.events.envelope import build_envelope
from app.adapters.events.event_store import SQLEventStore
from app.adapters.persistence.paragraph_repository import ParagraphRepositoryImpl
from app.adapters.persistence.task_repository import (
    ArticleTaskRepositoryImpl,
    ArticleVersionRepositoryImpl,
    ReflectionRoundRepositoryImpl,
)
from app.domain.article.paragraph import Paragraph
from app.domain.shared.errors import ConflictError, NotFoundError, ValidationError
from app.infrastructure.db.models import ArticleTaskORM
from app.infrastructure.events.publish import publish_task_event

logger = logging.getLogger(__name__)

router = APIRouter()


def _container(session: AsyncSession):
    return {
        "paragraphs": ParagraphRepositoryImpl(session),
        "reflection_rounds": ReflectionRoundRepositoryImpl(session),
    }


@router.get("/{version_id}")
async def get_version(version_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    paragraphs = await ParagraphRepositoryImpl(session).list_for_version(version_id)
    return {
        "data": {
            "id": str(version_id),
            "paragraphs": [
                {
                    "id": str(p.id),
                    "paragraph_id": p.paragraph_id,
                    "ordinal": p.ordinal,
                    "content_md": p.content_md,
                }
                for p in paragraphs
            ],
        }
    }


@router.get("/{version_id}/paragraphs")
async def list_paragraphs(version_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    """List paragraphs for an article version.

    Each row carries ``content_md`` so the article reader (TiptapEditor) can
    render the body without a second round-trip. The diff view also reads
    content from this endpoint — without ``content_md`` the diff columns
    silently render empty. The companion ``GET /{version_id}`` already
    returns content_md; this endpoint just had a regression where the body
    field was dropped from the projection.
    """
    paragraphs = await ParagraphRepositoryImpl(session).list_for_version(version_id)
    return {
        "data": [
            {
                "id": str(p.id),
                "paragraph_id": p.paragraph_id,
                "ordinal": p.ordinal,
                "content_md": p.content_md,
            }
            for p in paragraphs
        ]
    }


@router.get("/{version_id}/reflection-rounds")
async def list_reflection_rounds(
    version_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """Return every ``ReflectionRound`` whose ``article_version_id``
    matches, ordered ascending by ``round_index``.

    The graph (Step 3 / Step 4) writes rounds with
    ``article_version_id`` set to the version being reflected on. A round
    created *before* the rewrite that produces a new version therefore
    sits on the prior version — the UI timeline renders them in order to
    show what happened on each version.
    """
    deps = _container(session)
    rounds = await deps["reflection_rounds"].list_for_version(version_id)
    return {
        "data": [
            {
                "id": str(r.id),
                "run_id": str(r.run_id),
                "round_index": r.round_index,
                "article_version_id": str(r.article_version_id) if r.article_version_id else None,
                "issues": list(r.issues or []),
                "suggestions": list(r.suggestions or []),
                "rewrite_summary": r.rewrite_summary,
                "ai_score": r.ai_score,
                "needs_optimization": r.needs_optimization,
                "reflection_summary": r.reflection_summary,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rounds
        ]
    }


# ---------------------------------------------------------------------------
# 人工编辑最新正文(整篇 markdown 提交)
# ---------------------------------------------------------------------------

# 任务在哪些 status 下允许人工改正文。处于生成/反思/返工中时,LangGraph 节点
# 仍按 state[K_CURRENT_PARAGRAPHS] 推进,人工改 DB 会被下一轮 rewrite 覆盖,
# 且 checkpoint 不会感知;故禁止编辑。WAITING_REVIEW / COMPLETED 视为稳定期。
_EDITABLE_TASK_STATUSES = frozenset({"WAITING_REVIEW", "COMPLETED"})

# content_md 上限。20 万字符 ≈ 50-100KB markdown,远超单篇文章合理体量;
# 留作 DoS 护栏,真到上限需要分次提交。
_MAX_CONTENT_MD_LEN = 200_000


class _UpdateBodyBody(BaseModel):
    content_md: str = Field(min_length=1, max_length=_MAX_CONTENT_MD_LEN)
    acknowledge_loss: bool = Field(
        default=False,
        description="允许段落数从改前减少。减少但不传 = 409。",
    )


def _split_markdown_paragraphs(content_md: str) -> list[str]:
    """按空行(\n{2,})切 markdown 为段;strip + 过滤空段。"""
    parts = [seg.strip() for seg in content_md.split("\n\n")]
    return [seg for seg in parts if seg]


@router.patch("/{version_id}/body")
async def update_article_body(
    version_id: uuid.UUID,
    body: _UpdateBodyBody,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """人工编辑最新正文。原地覆盖 paragraphs(不新建 ArticleVersion)。

    编辑窗口:仅 task.status ∈ {WAITING_REVIEW, COMPLETED}。
    切段规则:``\\n{2,}`` 切,strip,过滤空段,顺序 = textarea 中相对位置。
    段落数减少必须带 ``acknowledge_loss=true``,否则 409。
    成功:re-invalidate 前端 paragraphs query(经 WS ARTICLE_BODY_EDITED 事件)。
    """
    version_repo = ArticleVersionRepositoryImpl(session)
    paragraph_repo = ParagraphRepositoryImpl(session)
    task_repo = ArticleTaskRepositoryImpl(session)

    version = await version_repo.get(version_id)
    if version is None:
        raise NotFoundError(f"article version {version_id} not found")

    # 任务状态校验:不在编辑窗口 → 409,带当前 status 便于前端提示。
    task = await task_repo.get(version.task_id)
    if task is None or task.status not in _EDITABLE_TASK_STATUSES:
        raise ConflictError(
            "当前任务状态下不允许编辑正文",
            code="TASK_NOT_EDITABLE",
            details={"status": task.status if task else None},
        )

    old_paragraphs = await paragraph_repo.list_for_version(version_id)
    old_count = len(old_paragraphs)

    new_segments = _split_markdown_paragraphs(body.content_md)
    new_count = len(new_segments)
    if new_count == 0:
        # Field(min_length=1) 已经挡了空字符串;但全空白会被 strip 滤光。
        raise ValidationError("content_md 切分后没有可用段落")

    if new_count < old_count and not body.acknowledge_loss:
        raise ConflictError(
            "段落数从 %d 减少到 %d,需 acknowledge_loss=true 确认" % (old_count, new_count),
            code="PARAGRAPH_LOSS_NOT_ACKNOWLEDGED",
            details={"old_count": old_count, "new_count": new_count},
        )

    new_paragraphs = [
        Paragraph(
            id=uuid.uuid4(),
            article_version_id=version_id,
            paragraph_id=f"p{index}",
            ordinal=index,
            content_md=segment,
        )
        for index, segment in enumerate(new_segments, start=1)
    ]
    persisted = await paragraph_repo.replace_all_for_version(version_id, new_paragraphs)

    # 触发 WS 事件 ARTICLE_BODY_EDITED:多端/多 tab 同步刷新最新正文。
    # payload.article_version_id 供前端 event_bridge 按现有约定解析。
    envelope = build_envelope(
        type_="ARTICLE_BODY_EDITED",
        task_id=version.task_id,
        run_id=version.run_id,
        sequence=0,
        payload={
            "article_version_id": str(version_id),
            "paragraph_count": len(persisted),
        },
    )
    try:
        await publish_task_event(envelope, event_store=SQLEventStore(session))
    except Exception as exc:  # noqa: BLE001
        # 事件发布失败不应阻塞编辑落库(对照 publish_task_event 的 best-effort
        # 语义)。log 而不 raise,客户端可走 REST refetch 兜底。
        logger.warning("ARTICLE_BODY_EDITED publish failed: %s", exc)

    return {
        "data": {
            "id": str(version_id),
            "paragraph_count": len(persisted),
            "paragraphs": [
                {
                    "id": str(p.id),
                    "paragraph_id": p.paragraph_id,
                    "ordinal": p.ordinal,
                    "content_md": p.content_md,
                }
                for p in persisted
            ],
        }
    }
