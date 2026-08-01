"""Persistence helpers shared by generate_draft + rewrite nodes.

Both nodes produce a list of paragraph dicts and must materialise them into
``ArticleVersion`` / ``Paragraph`` rows. The helper keeps the write logic in
one place so the create/rewrite behaviour stays consistent (paragraph_id
stability for FR-011).

**Independent-transaction contract (2026-07-24, SC-002 fix):**
``persist_article_version`` opens its OWN ``transaction()`` block and
commits before returning. This mirrors ``start_stage`` / ``finish_stage``
in ``_state.py``: the rows are visible to a separate DB connection the
moment the function returns, instead of being trapped inside the graph's
outer session until run-end.

Without this, the STAGE_COMPLETED WS event would invalidate the frontend
stages query and the new ``StageTimeline`` would mount
``StageArticlePreview``, but ``useParagraphs`` would call
``GET /article-versions/{id}/paragraphs`` on a different connection — which
could not see the paragraphs (still unflushed in the outer session) — and
the draft body rendered empty until a manual page refresh. The "实时阶段
进度 DRAFT 正文空,刷新后正常" bug.
"""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence.paragraph_repository import ParagraphRepositoryImpl
from app.adapters.persistence.task_repository import (
    ArticleVersionRepositoryImpl,
    TaskRunRepositoryImpl,
)
from app.domain.article.paragraph import Paragraph as _Paragraph
from app.domain.task.task_run import ArticleVersion
from app.infrastructure.db.models import ArticleVersionORM

logger = logging.getLogger(__name__)


#: 段落分隔符契约:人工编辑入口 ``PATCH /article-versions/{id}/body`` 用
#: ``\n\n`` 切段(``articles.py::_split_markdown_paragraphs``),前端预填用
#: ``\n\n`` 拼段(``EditArticleBodyButton::paragraphsToMarkdown``)。二者互逆的
#: **前提是「单段 content_md 内部不含 \n\n」**——一旦 LLM 在一段里输出空行
#: (段内 loose list / 引用块 / 代码块前后,或模型直接分段),join→split 往返就会
#: 把这一段误切成多段,导致编辑后段落数膨胀。本函数在落库前把段内连续空行
#: 压成单换行,从源头守住契约。
#:
#: 代价:markdown 代码块(``` ```)内部的空行也会被压平。这是可接受的——段落
#: 领域模型的语义本就是「一段 = 一个不含空行的 markdown 块」,需要多块结构时
#: 应拆成多个 Paragraph,而非塞进单段。
_BLANK_LINE_RE = re.compile(r"\n{2,}")
_CRLF_RE = re.compile(r"\r\n?")


def _normalize_paragraph_content(raw: str) -> str:
    """规整单段 ``content_md``:跨平台换行归一 + 连续空行压成单换行 + strip。

    是编辑入口 ``_split_markdown_paragraphs`` 的逆运算前提:保证段内不含
    ``\n\n``,使 ``paragraphsToMarkdown → _split_markdown_paragraphs`` 往返
    段落数恒定(见上方模块级契约注释)。
    """
    crlf_stripped = _CRLF_RE.sub("\n", raw)
    collapsed = _BLANK_LINE_RE.sub("\n", crlf_stripped)
    return collapsed.strip()



async def _next_version_index(session: AsyncSession, task_id: uuid.UUID) -> int:
    """Return the ``version_index`` for the next article version — task-wide
    monotonic (NOT per-run).

    The old per-run query (``run_id == run_id``) reset the counter on every
    rework run, so run1 and run2 each produced a ``version_index=1``,
    colliding across the task and confusing the version picker / diff view /
    reflection-rounds resolution. Querying the max across the whole task
    makes version_index unique and monotonically increasing.
    """
    stmt = (
        select(ArticleVersionORM.version_index)
        .where(ArticleVersionORM.task_id == task_id)
        .order_by(ArticleVersionORM.version_index.desc())
        .limit(1)
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    return (int(row) if row is not None else 0) + 1


async def persist_article_version(
    *,
    run_id: uuid.UUID,
    title: str,
    paragraphs: list[dict[str, Any]],
) -> ArticleVersion:
    """Create an ``ArticleVersion`` + its ``Paragraph`` rows and commit.

    ``paragraphs`` is the LLM JSON payload (``paragraph_id``, ``ordinal``,
    ``content_md``). Article-level citation tracking lives on the TaskRun
    (``selected_material_ids``); per-paragraph chunk citations were removed
    in phase 2.

    The write happens inside one independent ``transaction()`` block (NOT
    the caller's session) — see module docstring. Caller does not need to
    (and should not) commit any outer transaction after this returns.
    """
    # Lazy import keeps the module import-light and avoids a circular
    # load through infrastructure.db.session at import time.
    from app.infrastructure.db.session import transaction

    async with transaction() as session:
        run_repo = TaskRunRepositoryImpl(session)
        version_repo = ArticleVersionRepositoryImpl(session)
        paragraph_repo = ParagraphRepositoryImpl(session)

        run = await run_repo.get(run_id)
        if run is None:
            raise ValueError(f"run {run_id} not found while persisting article version")

        version_index = await _next_version_index(session, run.task_id)
        version = ArticleVersion(
            run_id=run_id,
            task_id=run.task_id,
            version_index=version_index,
            title=title,
            status="WAITING_REVIEW",
            snapshot_diff_summary={},
        )
        await version_repo.add(version)
        await session.flush()  # populate version.id for the FK below

        # Ordinal is the 1-based display order within the version. The LLM's
        # ``ordinal`` field is advisory and NOT to be trusted verbatim: when
        # the model omits it, the ``ArticleParagraph`` schema default (1)
        # lands on EVERY paragraph via ``model_dump()``, and a real model can
        # also emit duplicates. Trusting it inserts two rows with the same
        # ``(article_version_id, ordinal)`` → UniqueViolation on the second
        # flush (the rewrite-node crash with ``Key (..., ordinal)=(..., 1)
        # already exists``). So: stable-sort by the advisory ordinal first
        # (honours a valid, unique LLM ordering; Python's stable sort keeps
        # payload order for ties/defaults), then assign sequential ordinals
        # from list position — the authoritative source of paragraph order.
        ordered = sorted(paragraphs, key=lambda p: int(p.get("ordinal") or 0))
        seen_ids: set[str] = set()
        for index, p in enumerate(ordered, start=1):
            stable = (p.get("paragraph_id") or "").strip()
            if not stable:
                raise ValueError("LLM produced a paragraph without paragraph_id")
            # Dedupe paragraph_id WITHIN this version: the LLM can emit the
            # same anchor twice (notably when shuffling paragraphs during a
            # rewrite), which trips the ``(article_version_id, paragraph_id)``
            # unique constraint on the second insert. Keep the FIRST
            # occurrence's id unchanged so cross-version FR-011 diff alignment
            # still works for the canonical paragraph; only later duplicates
            # get a ``_<n>`` suffix. The frontend ``ArticleDiffView`` indexes
            # by paragraph_id, so a uniquely-suffixed duplicate becomes a
            # visible diff row instead of being silently dropped by its
            # ``seen`` skip. Missing/blank id is still a hard error above.
            if stable in seen_ids:
                base = stable
                n = 2
                while stable in seen_ids:
                    stable = f"{base}_{n}"
                    n += 1
                logger.warning(
                    "duplicate paragraph_id %r in version %s; renamed the "
                    "later occurrence to %r to satisfy the unique constraint",
                    base,
                    version.id,
                    stable,
                )
            seen_ids.add(stable)
            para = _Paragraph(
                article_version_id=version.id,
                paragraph_id=stable,
                ordinal=index,
                content_md=_normalize_paragraph_content(p.get("content_md") or ""),
            )
            await paragraph_repo.add(para)
            await session.flush()

    # session auto-committed on exit. With ``expire_on_commit=False`` in the
    # session factory, the returned ``version`` keeps its attributes
    # (id, version_index, task_id, run_id, title, status) accessible to
    # callers without re-fetching.
    return version


__all__ = ["persist_article_version"]
