"""Writing style + version repository port (2026-07-29 reversal).

Ports split into two layers:
  * **Style group** methods (`add_style`, `get_style`, `list_styles`,
    `count_styles`, `count_tasks_referencing_style`, `count_versions_for_style`)
    — manage the ``writing_styles`` row plus aggregate lookups.
  * **Version** methods (`add_version`, `get_version`, `get_current_version`,
    `list_versions_for_style`, `set_current_version`, `delete_version`,
    `count_tasks_referencing_version`) — operate on the
    ``writing_style_versions`` child table.

The two layers are independent on the wire: ``WritingStyleORM`` and
``WritingStyleVersionORM`` are separate SQLAlchemy tables. Application
handlers compose them into transactions (the repository does NOT own the
transaction; the surrounding ``get_session()`` dependency does).

**Why no DB-level FK on ``writing_styles.current_version_id``?**

The pointer is application-layer validated via a guarded
``UPDATE ... WHERE EXISTS(version belongs to style)`` in
``set_current_version``. This avoids a circular FK with the version table
(whose own FK back to writing_styles has ``ON DELETE CASCADE`` for the
"with nothing referencing me" cleanup path), and avoids ordering hazards
during style deletion.
"""
from __future__ import annotations

import uuid
from typing import Protocol

from app.domain.style.evolution import StyleEvolutionProposal
from app.domain.style.style import StyleVersion, WritingStyle


class StyleRepository(Protocol):
    # ---------- style-group writes ----------

    async def add_style(self, style: WritingStyle) -> None:
        """Insert a new style row.

        ``current_version_id`` is left NULL; the caller follows with
        ``add_version(...)`` then ``set_current_version(...)`` to materialise
        the initial version (or any subsequent version) in the same
        transaction. The two-step flow keeps the port linear and lets
        the application layer enforce "≥ 1 version" at the boundary it
        owns.
        """

    async def rename_style(self, style_id: uuid.UUID, new_name: str) -> bool:
        """Rename via guarded UPDATE; returns True if exactly one row changed.

        Returns False when the style does not exist or ``new_name`` is
        identical to the current name (no-op). Domain length validation is
        the caller's responsibility.
        """

    async def delete_style(self, style_id: uuid.UUID) -> None:
        """Hard delete.

        Caller MUST have already verified no article task references the
        style (via ``count_tasks_referencing_style``). The
        ``writing_style_versions`` rows cascade via ON DELETE CASCADE.
        """

    # ---------- style-group reads ----------

    async def get_style(self, style_id: uuid.UUID) -> WritingStyle | None: ...
    async def list_styles(
        self,
        *,
        keyword: str | None = None,
        owner_id: uuid.UUID | None = None,
        sort_by: str = "updated_at",
        order: str = "desc",
        limit: int = 100,
        offset: int = 0,
    ) -> list[WritingStyle]: ...
    async def count_styles(
        self,
        *,
        keyword: str | None = None,
        owner_id: uuid.UUID | None = None,
    ) -> int: ...

    async def count_versions_for_style(self, style_id: uuid.UUID) -> int:
        """How many ``writing_style_versions`` rows belong to this style.

        Used by ``delete_version`` to refuse the last remaining version
        (the style must always have ≥ 1 version to back ``current_version_id``
        for any in-flight drafter).
        """

    async def count_tasks_referencing_style(self, style_id: uuid.UUID) -> int:
        """JOIN-based count across the chain.

        Critical: counts tasks whose ``style_version_id`` resolves to a
        version whose parent is the given ``style_id``. This is the
        **structural fix** for the B2 silent-count-zero bug the deprecated
        direct ``article_tasks.style_id == style_id`` comparison suffered
        from after the 2026-07-24 deversion.
        """

    # ---------- version writes ----------

    async def add_version(self, version: StyleVersion) -> None: ...
    async def set_current_version(
        self, style_id: uuid.UUID, version_id: uuid.UUID
    ) -> bool:
        """Atomic guarded UPDATE on the style row.

        The single SQL statement:

          UPDATE writing_styles
             SET current_version_id = :version_id
           WHERE id = :style_id
             AND EXISTS (
                  SELECT 1 FROM writing_style_versions v
                   WHERE v.id = :version_id
                     AND v.writing_style_id = :style_id
             )

        Membership verification and write happen in one statement, so a
        race against a concurrent version insert or a foreign-version
        switch is detected by ``rowcount == 0`` → caller raises 404.
        Returns True iff exactly one row was updated.
        """

    async def delete_version(
        self, style_id: uuid.UUID, version_id: uuid.UUID
    ) -> bool:
        """Single-row DELETE; returns True iff one row was deleted.

        Caller MUST have already checked (a) version is not the current
        one, (b) version is not task-referenced, (c) version is not the
        last remaining, (d) version belongs to style. This repository
        method only does the final ``DELETE ... WHERE id=:vid AND
        writing_style_id=:style_id`` — even with the upstream guards the
        extra filter on ``writing_style_id`` defends against a TOCTOU
        race that removed the version between caller's check and the
        write.
        """

    # ---------- version reads ----------

    async def get_version(
        self, version_id: uuid.UUID
    ) -> StyleVersion | None: ...

    async def get_current_version(
        self, style_id: uuid.UUID
    ) -> StyleVersion | None:
        """Read the version pointed at by ``writing_styles.current_version_id``.

        Returns None when the style has no current version (a transient
        state allowed briefly during migration / creation). Callers that
        require a current version MUST raise (e.g. ``CreateTaskHandler``
        rejects 409 when this returns None).
        """

    async def list_versions_for_style(
        self, style_id: uuid.UUID, *, limit: int = 100, offset: int = 0
    ) -> list[StyleVersion]:
        """Ordered by ``created_at DESC`` so the newest candidates come first.
        """

    async def count_tasks_referencing_version(
        self, version_id: uuid.UUID
    ) -> int:
        """Used by the version-delete guard to refuse deleting a version
        that any task still snapshots.
        """


class StyleEvolutionProposalRepository(Protocol):
    """Persistence port for style-evolution proposals (self-evolving style).

    One row per human-triggered diagnosis; doubles as the style's evolution
    memory. See ``docs/style-self-evolution-design.md``.

    The repository does NOT own the transaction (the surrounding
    ``get_session()`` does); mutate methods call ``flush()`` only.
    """

    async def add(self, proposal: StyleEvolutionProposal) -> None:
        """Insert a new PENDING proposal (STYLE carries a candidate version id)."""

    async def get(
        self, proposal_id: uuid.UUID
    ) -> StyleEvolutionProposal | None: ...

    async def list_for_style(
        self,
        style_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[StyleEvolutionProposal], int]:
        """PENDING-first then newest. ``status`` filters (e.g. ``"PENDING"`` for
        the review queue). Returns ``(rows, total)`` for pagination."""

    async def update(self, proposal: StyleEvolutionProposal) -> None:
        """Persist a decision (status / decision_note / decided_*). Caller
        MUST have mutated the entity via ``accept`` / ``accept_edited`` /
        ``reject`` first; this writes the resulting fields."""

    async def recent_for_style(
        self, style_id: uuid.UUID, limit: int = 10
    ) -> list[StyleEvolutionProposal]:
        """Read recent DECIDED proposals for the evolution-memory prompt
        prefix. PENDING rows carry no verdict yet → excluded. Newest-first."""