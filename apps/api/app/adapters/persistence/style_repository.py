"""Style + version persistence adapter (SQLModel) — 2026-07-29 reversal.

Implements `StyleRepository` port using SQLAlchemy async session. Methods that
mutate state call `flush()` only — the surrounding `get_session()` dependency
is responsible for `commit()`/`rollback()`.

Design (revised 2026-07-29): a style is a **group** with 1..N
``WritingStyleVersionORM`` rows. ``WritingStyleORM`` holds metadata +
``current_version_id`` pointer (no DB FK). ``WritingStyleVersionORM`` holds
the ``description`` + ``source`` + ``version_label``. Tasks pin a specific
version via ``article_tasks.style_version_id`` (FK → versions); the drafter
reads the version row directly, eliminating the dual-source-of-truth bug.

Guarded writes (``set_current_version``, ``delete_version``) verify the
target row in the same SQL statement as the write — see the ``WHERE EXISTS``
and the ``... AND writing_style_id = :style_id`` filters. The repository
returns True/False on these writes; the application layer translates False
into 404 (or 409, depending on which guard the caller was checking).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.persistence._mapping import evolution_proposal_from_orm
from app.domain.style.evolution import StyleEvolutionProposal
from app.domain.style.style import StyleVersion, WritingStyle
from app.infrastructure.db.models import (
    StyleEvolutionProposalORM,
    WritingStyleORM,
    WritingStyleVersionORM,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class StyleRepositoryImpl:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # =================================================================
    # Style-group writes
    # =================================================================

    async def add_style(self, style: WritingStyle) -> None:
        orm = WritingStyleORM(
            id=style.id,
            name=style.name,
            owner_id=style.owner_id,
            current_version_id=None,  # caller adds the initial version next
            created_at=style.created_at,
            updated_at=style.updated_at,
        )
        self._session.add(orm)
        await self._session.flush()

    async def rename_style(self, style_id: uuid.UUID, new_name: str) -> bool:
        result = await self._session.execute(
            update(WritingStyleORM)
            .where(WritingStyleORM.id == style_id, WritingStyleORM.name != new_name)
            .values(name=new_name, updated_at=_utc_now())
        )
        await self._session.flush()
        return int(result.rowcount or 0) == 1

    async def delete_style(self, style_id: uuid.UUID) -> None:
        await self._session.execute(
            delete(WritingStyleORM).where(WritingStyleORM.id == style_id)
        )
        await self._session.flush()

    # =================================================================
    # Style-group reads
    # =================================================================

    async def get_style(self, style_id: uuid.UUID) -> WritingStyle | None:
        row = (
            await self._session.execute(
                select(WritingStyleORM).where(WritingStyleORM.id == style_id)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return self._hydrate_style(row)

    async def list_styles(
        self,
        *,
        keyword: str | None = None,
        owner_id: uuid.UUID | None = None,
        sort_by: str = "updated_at",
        order: str = "desc",
        limit: int = 100,
        offset: int = 0,
    ) -> list[WritingStyle]:
        stmt = select(WritingStyleORM)

        if keyword:
            # ``writing_styles`` no longer carries ``description`` (it lives
            # on the versions table). Keyword search hits ``name`` only on
            # the style row; if the user wanted description-text search,
            # the route would have to JOIN the current version (out of
            # scope for this PR — surfaces in the version list instead).
            like = f"%{keyword}%"
            stmt = stmt.where(WritingStyleORM.name.ilike(like))
        if owner_id is not None:
            stmt = stmt.where(WritingStyleORM.owner_id == owner_id)

        sort_col = {
            "updated_at": WritingStyleORM.updated_at,
            "created_at": WritingStyleORM.created_at,
            "name": WritingStyleORM.name,
        }.get(sort_by, WritingStyleORM.updated_at)
        stmt = stmt.order_by(sort_col.desc() if order == "desc" else sort_col.asc())
        stmt = stmt.limit(limit).offset(offset)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._hydrate_style(r) for r in rows]

    async def count_styles(
        self,
        *,
        keyword: str | None = None,
        owner_id: uuid.UUID | None = None,
    ) -> int:
        stmt = select(func.count(WritingStyleORM.id))
        if keyword:
            like = f"%{keyword}%"
            stmt = stmt.where(WritingStyleORM.name.ilike(like))
        if owner_id is not None:
            stmt = stmt.where(WritingStyleORM.owner_id == owner_id)
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def count_versions_for_style(self, style_id: uuid.UUID) -> int:
        stmt = select(func.count(WritingStyleVersionORM.id)).where(
            WritingStyleVersionORM.writing_style_id == style_id
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def count_tasks_referencing_style(self, style_id: uuid.UUID) -> int:
        """Structural fix for B2 — JOIN across the task → version → style chain.

        Direct ``article_tasks.style_id == style_id`` would always be 0 now
        that ``article_tasks.style_id`` is the FK to ``writing_style_versions``
        (renamed ``style_version_id``). Counting references to a *style* must
        walk the chain: every task that pinned any of the style's versions
        counts.
        """
        from app.infrastructure.db.models import ArticleTaskORM

        stmt = (
            select(func.count(ArticleTaskORM.id))
            .join(
                WritingStyleVersionORM,
                ArticleTaskORM.style_version_id == WritingStyleVersionORM.id,
            )
            .where(WritingStyleVersionORM.writing_style_id == style_id)
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    # =================================================================
    # Version writes
    # =================================================================

    async def add_version(self, version: StyleVersion) -> None:
        orm = WritingStyleVersionORM(
            id=version.id,
            writing_style_id=version.writing_style_id,
            description=version.description,
            source=version.source,
            version_label=version.version_label,
            created_at=version.created_at,
            created_by=version.created_by,
        )
        self._session.add(orm)
        await self._session.flush()

    async def set_current_version(
        self, style_id: uuid.UUID, version_id: uuid.UUID
    ) -> bool:
        """Single guarded UPDATE; returns True iff rowcount == 1.

        The ``WHERE EXISTS`` clause proves the version belongs to the style
        BEFORE the write — no TOCTOU race against a concurrent insert /
        delete. The outer ``WHERE id = :style_id`` makes the rowcount 0 if
        the style itself is missing.
        """
        member_clause = select(1).where(
            WritingStyleVersionORM.id == version_id,
            WritingStyleVersionORM.writing_style_id == style_id,
        )
        stmt = (
            update(WritingStyleORM)
            .where(
                WritingStyleORM.id == style_id,
                exists(member_clause),
            )
            .values(current_version_id=version_id, updated_at=_utc_now())
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(result.rowcount or 0) == 1

    async def delete_version(
        self, style_id: uuid.UUID, version_id: uuid.UUID
    ) -> bool:
        stmt = (
            delete(WritingStyleVersionORM)
            .where(
                WritingStyleVersionORM.id == version_id,
                WritingStyleVersionORM.writing_style_id == style_id,
            )
        )
        result = await self._session.execute(stmt)
        await self._session.flush()
        return int(result.rowcount or 0) == 1

    # =================================================================
    # Version reads
    # =================================================================

    async def get_version(
        self, version_id: uuid.UUID
    ) -> StyleVersion | None:
        row = (
            await self._session.execute(
                select(WritingStyleVersionORM).where(
                    WritingStyleVersionORM.id == version_id
                )
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return self._hydrate_version(row)

    async def get_current_version(
        self, style_id: uuid.UUID
    ) -> StyleVersion | None:
        """Resolve the version that ``writing_styles.current_version_id`` points at.

        Returns ``None`` when (a) the style itself is missing or (b) the
        pointer is NULL (transient during create — see port docstring).
        Two SELECTs (style then version); both cheap, both index-anchored.
        A single JOIN would also work but the explicit None-on-missing
        semantics here are easier to reason about for ``CreateTask``.
        """
        style_row = (
            await self._session.execute(
                select(WritingStyleORM.current_version_id).where(
                    WritingStyleORM.id == style_id
                )
            )
        ).scalar_one_or_none()
        if style_row is None:
            return None
        return await self.get_version(style_row)

    async def list_versions_for_style(
        self, style_id: uuid.UUID, *, limit: int = 100, offset: int = 0
    ) -> list[StyleVersion]:
        stmt = (
            select(WritingStyleVersionORM)
            .where(WritingStyleVersionORM.writing_style_id == style_id)
            .order_by(WritingStyleVersionORM.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._hydrate_version(r) for r in rows]

    async def count_tasks_referencing_version(
        self, version_id: uuid.UUID
    ) -> int:
        from app.infrastructure.db.models import ArticleTaskORM

        stmt = select(func.count(ArticleTaskORM.id)).where(
            ArticleTaskORM.style_version_id == version_id
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    # =================================================================
    # Hydration helpers
    # =================================================================

    @staticmethod
    def _hydrate_style(row: WritingStyleORM) -> WritingStyle:
        # ``description`` no longer lives here (see module docstring); the
        # caller hydrates the current version separately via
        # ``get_current_version``. We carry ``current_version_id`` on the
        # domain aggregate so the application layer can decide whether
        # ``CreateTask`` etc need to assert it.
        return WritingStyle(
            id=row.id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            name=row.name,
            owner_id=row.owner_id,
            current_version_id=row.current_version_id,
        )

    @staticmethod
    def _hydrate_version(row: WritingStyleVersionORM) -> StyleVersion:
        return StyleVersion(
            id=row.id,
            writing_style_id=row.writing_style_id,
            description=row.description or "",
            source=row.source,
            version_label=row.version_label,
            created_at=row.created_at,
            created_by=row.created_by,
        )


class StyleEvolutionProposalRepositoryImpl:
    """SQLAlchemy impl of ``StyleEvolutionProposalRepository``.

    Mutate methods call ``flush()`` only; the surrounding ``get_session()``
    owns commit/rollback (same convention as ``StyleRepositoryImpl``).
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, proposal: StyleEvolutionProposal) -> None:
        orm = StyleEvolutionProposalORM(
            id=proposal.id,
            style_id=proposal.style_id,
            triggered_by_task_id=proposal.triggered_by_task_id,
            triggered_by_review_id=proposal.triggered_by_review_id,
            triggered_by_version_id=proposal.triggered_by_version_id,
            triggered_paragraph_ids=list(proposal.triggered_paragraph_ids),
            root_cause=proposal.root_cause,
            diagnosis_report=proposal.diagnosis_report,
            proposed_version_id=proposal.proposed_version_id,
            diagnose_base_style_version_id=proposal.diagnose_base_style_version_id,
            status=proposal.status,
            decision_note=proposal.decision_note,
            decided_by=proposal.decided_by,
            decided_at=proposal.decided_at,
            created_at=proposal.created_at,
            updated_at=proposal.updated_at,
        )
        self._session.add(orm)
        await self._session.flush()

    async def get(
        self, proposal_id: uuid.UUID
    ) -> StyleEvolutionProposal | None:
        row = (
            await self._session.execute(
                select(StyleEvolutionProposalORM).where(
                    StyleEvolutionProposalORM.id == proposal_id
                )
            )
        ).scalar_one_or_none()
        return None if row is None else evolution_proposal_from_orm(row)

    async def list_for_style(
        self,
        style_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[StyleEvolutionProposal], int]:
        stmt = select(StyleEvolutionProposalORM).where(
            StyleEvolutionProposalORM.style_id == style_id
        )
        if status is not None:
            stmt = stmt.where(StyleEvolutionProposalORM.status == status)
        # PENDING surfaces first (actionable), then newest — so the review
        # queue's open proposals sit on top of the history.
        stmt = stmt.order_by(
            (StyleEvolutionProposalORM.status != "PENDING"),
            StyleEvolutionProposalORM.created_at.desc(),
        ).limit(limit).offset(offset)
        rows = (await self._session.execute(stmt)).scalars().all()

        count_stmt = select(func.count(StyleEvolutionProposalORM.id)).where(
            StyleEvolutionProposalORM.style_id == style_id
        )
        if status is not None:
            count_stmt = count_stmt.where(
                StyleEvolutionProposalORM.status == status
            )
        total = int((await self._session.execute(count_stmt)).scalar_one())
        return [evolution_proposal_from_orm(r) for r in rows], total

    async def update(self, proposal: StyleEvolutionProposal) -> None:
        """Write the decision fields. Only verdict-derived columns are
        touched; immutable audit columns (root_cause / proposed_version_id /
        triggered_by_*) are never rewritten here."""
        stmt = (
            update(StyleEvolutionProposalORM)
            .where(StyleEvolutionProposalORM.id == proposal.id)
            .values(
                status=proposal.status,
                decision_note=proposal.decision_note,
                decided_by=proposal.decided_by,
                decided_at=proposal.decided_at,
                updated_at=_utc_now(),
            )
        )
        await self._session.execute(stmt)
        await self._session.flush()

    async def recent_for_style(
        self, style_id: uuid.UUID, limit: int = 10
    ) -> list[StyleEvolutionProposal]:
        stmt = (
            select(StyleEvolutionProposalORM)
            .where(
                StyleEvolutionProposalORM.style_id == style_id,
                StyleEvolutionProposalORM.status.in_(
                    ("ACCEPTED", "ACCEPTED_EDITED", "REJECTED")
                ),
            )
            .order_by(StyleEvolutionProposalORM.created_at.desc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [evolution_proposal_from_orm(r) for r in rows]