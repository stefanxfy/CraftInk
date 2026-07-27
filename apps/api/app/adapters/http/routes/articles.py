"""Article version HTTP routes (US1 / US5)."""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.infrastructure.db.session import get_session

from app.adapters.persistence.paragraph_repository import ParagraphRepositoryImpl
from app.adapters.persistence.task_repository import ReflectionRoundRepositoryImpl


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
