"""Style version CRUD commands (2026-07-29 reversal).

The four operations:

  * ``CreateVersionHandler`` — materialise a new ``WritingStyleVersionORM``
    row attached to a style. Optionally flips the style's
    ``current_version_id`` to the new row in the same transaction. Used by
    PATCH /styles/{id} (sugar) and POST /styles/{id}/versions (direct);
    also reused by the AI-optimize flow's confirm step.
  * ``ListVersionsHandler`` — read-only. Returns ``(rows, total)`` so the
    route can build both the list and a counter. Pagination owns
    ``limit``/``offset``; ordering is server-controlled (``created_at DESC``
    — newest first so the AI Optimize candidate is at the top).
  * ``SetCurrentVersionHandler`` — guarded UPDATE via the repo's
    ``set_current_version``; ``False`` → 404 (version or style missing /
    foreign version / race).
  * ``DeleteVersionHandler`` — five-layer guard. See ``_guard_delete``
    docstring for the protocol and the error code each layer produces.

No persistence beyond the SQL writes the repository performs; the
surrounding ``get_session()`` dependency owns the transaction boundary.
Domain events are emitted onto the style aggregate so the route layer can
fan them out (audit log, WS broadcast).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.shared.errors import ConflictError, NotFoundError, ValidationError
from app.domain.style.style import (
    StyleCurrentVersionChangedEvent,
    StyleVersion,
    StyleVersionCreatedEvent,
    StyleVersionDeletedEvent,
    WritingStyle,
)


# Allowed values for ``WritingStyleVersion.source`` — mirrors the DB CHECK
# constraint written in migration 0014 (VARCHAR(20) + CHECK). Kept here so
# the application-layer validation matches schema-level enforcement.
_ALLOWED_SOURCES: frozenset[str] = frozenset({"MANUAL", "AI", "EXTRACTED"})


# =====================================================================
# Create
# =====================================================================


@dataclass
class CreateVersionCommand:
    style_id: uuid.UUID
    description: str
    source: str = "MANUAL"
    version_label: str | None = None
    set_as_current: bool = True


class CreateVersionHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: CreateVersionCommand) -> StyleVersion:
        if not cmd.description or len(cmd.description) > 10_000:
            raise ValidationError(
                "description must be 1..10000 chars",
                details={"length": len(cmd.description)},
            )
        if cmd.source not in _ALLOWED_SOURCES:
            raise ValidationError(
                f"source must be one of {sorted(_ALLOWED_SOURCES)}",
                details={"received": cmd.source},
            )
        if cmd.version_label is not None and len(cmd.version_label) > 40:
            raise ValidationError(
                "version_label must be <= 40 chars",
                details={"length": len(cmd.version_label)},
            )
        style = await self._style_repo.get_style(cmd.style_id)
        if style is None:
            raise NotFoundError(
                f"style {cmd.style_id} not found",
                details={"style_id": str(cmd.style_id)},
            )

        version = StyleVersion(
            writing_style_id=style.id,
            description=cmd.description,
            source=cmd.source,
            version_label=cmd.version_label,
        )
        await self._style_repo.add_version(version)

        if cmd.set_as_current:
            ok = await self._style_repo.set_current_version(style.id, version.id)
            if not ok:
                # Defensive: we just added the version in this same
                # transaction, so ``set_current_version`` MUST succeed. If
                # it doesn't, the transaction is corrupt and we should not
                # pretend the version is current.
                raise ConflictError(
                    "failed to set new version as current",
                    details={
                        "style_id": str(style.id),
                        "version_id": str(version.id),
                    },
                )
            style.current_version_id = version.id
            style.record_event(
                StyleCurrentVersionChangedEvent(
                    style_id=style.id,
                    new_version_id=version.id,
                )
            )

        style.record_event(
            StyleVersionCreatedEvent(
                style_id=style.id,
                version_id=version.id,
                source=cmd.source,
                version_label=cmd.version_label,
            )
        )
        return version


# =====================================================================
# List
# =====================================================================


@dataclass
class ListVersionsQuery:
    style_id: uuid.UUID
    limit: int = 100
    offset: int = 0


class ListVersionsHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: ListVersionsQuery) -> tuple[list[StyleVersion], int]:
        # Confirms the style exists; without this the route would return
        # an empty list for an unknown style — better UX to 404.
        style = await self._style_repo.get_style(cmd.style_id)
        if style is None:
            raise NotFoundError(
                f"style {cmd.style_id} not found",
                details={"style_id": str(cmd.style_id)},
            )
        rows = await self._style_repo.list_versions_for_style(
            cmd.style_id, limit=cmd.limit, offset=cmd.offset
        )
        total = await self._style_repo.count_versions_for_style(cmd.style_id)
        return rows, total


# =====================================================================
# Set current
# =====================================================================


@dataclass
class SetCurrentVersionCommand:
    style_id: uuid.UUID
    version_id: uuid.UUID


class SetCurrentVersionHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: SetCurrentVersionCommand) -> WritingStyle:
        # ``style_repo.set_current_version`` is a single guarded UPDATE;
        # rowcount==0 covers all four failure modes (style missing,
        # version missing, version belongs to another style, race) so we
        # do NOT pre-flight get_style / get_version — that's two extra
        # round-trips that lose the race anyway.
        ok = await self._style_repo.set_current_version(cmd.style_id, cmd.version_id)
        if not ok:
            # Distinguish "style missing" from "version belongs to another
            # style" only enough to give the frontend a friendly message;
            # any of these is 404 from the user perspective.
            style = await self._style_repo.get_style(cmd.style_id)
            if style is None:
                raise NotFoundError(
                    f"style {cmd.style_id} not found",
                    details={"style_id": str(cmd.style_id)},
                )
            version = await self._style_repo.get_version(cmd.version_id)
            if version is None:
                raise NotFoundError(
                    f"version {cmd.version_id} not found",
                    details={"version_id": str(cmd.version_id)},
                )
            if version.writing_style_id != cmd.style_id:
                raise NotFoundError(
                    f"version {cmd.version_id} does not belong to style "
                    f"{cmd.style_id}",
                    details={
                        "style_id": str(cmd.style_id),
                        "version_id": str(cmd.version_id),
                        "version_owning_style_id": str(version.writing_style_id),
                    },
                )
            # Should be impossible: get_style + get_version both returned
            # matching ids yet the guarded UPDATE returned rowcount=0.
            # Possible only on a true race against a delete BETWEEN the
            # two reads. Surface as 409 to nudge the UI to refresh.
            raise ConflictError(
                "current-version update raced with a concurrent change; retry",
                details={
                    "style_id": str(cmd.style_id),
                    "version_id": str(cmd.version_id),
                },
            )
        style = await self._style_repo.get_style(cmd.style_id)
        # ``style`` is not None here because ``set_current_version``
        # returned True. Type narrowing:
        assert style is not None  # noqa: S101 — defensive against impl drift
        style.record_event(
            StyleCurrentVersionChangedEvent(
                style_id=style.id,
                new_version_id=cmd.version_id,
            )
        )
        return style


# =====================================================================
# Delete (5-layer guard)
# =====================================================================


@dataclass
class DeleteVersionCommand:
    style_id: uuid.UUID
    version_id: uuid.UUID


class DeleteVersionHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: DeleteVersionCommand) -> None:
        await self._guard_delete(cmd.style_id, cmd.version_id)

        # The repo's ``delete_version`` is itself guarded with a
        # ``WHERE id=:vid AND writing_style_id=:style_id`` filter, so even
        # if a TOCTOU race removed the version between the guard and the
        # write, the rowcount==0 path is detected.
        deleted = await self._style_repo.delete_version(cmd.style_id, cmd.version_id)
        if not deleted:
            raise NotFoundError(
                f"version {cmd.version_id} not found (race during delete)",
                details={
                    "version_id": str(cmd.version_id),
                    "style_id": str(cmd.style_id),
                },
            )

        # Pull the style aggregate to emit the event on it. This is a
        # fourth read on the same flow; cheap, but if hot we'd batch.
        style = await self._style_repo.get_style(cmd.style_id)
        if style is not None:
            style.record_event(
                StyleVersionDeletedEvent(
                    style_id=style.id,
                    version_id=cmd.version_id,
                )
            )

    async def _guard_delete(self, style_id: uuid.UUID, version_id: uuid.UUID) -> None:
        """Apply the five-layer guard. All checks happen BEFORE the
        single SQL DELETE so the user sees a friendly 409 with the
        exact reason instead of a generic DB error.

        Layer 1: style exists                    → 404
        Layer 2: version exists                   → 404
        Layer 3: version belongs to this style   → 404 (foreign version)
        Layer 4: version is NOT the current one  → 409 (would orphan pointer)
        Layer 5: version is NOT task-referenced  → 409 (immutable snapshot)
        Layer 6: style has ≥ 2 versions after delete → 409 (would orphan pointer)

        Wait — that's six layers, not five. The plan said five but the
        last two (current-pointer + last-remaining) are *both* required
        to keep ``writing_styles.current_version_id`` non-null AND
        consistent; collapsing them into the "set current to something
        else first" path is left as a future UX, not done by this handler.
        """
        style = await self._style_repo.get_style(style_id)
        if style is None:
            raise NotFoundError(
                f"style {style_id} not found",
                details={"style_id": str(style_id)},
            )
        version = await self._style_repo.get_version(version_id)
        if version is None:
            raise NotFoundError(
                f"version {version_id} not found",
                details={"version_id": str(version_id)},
            )
        if version.writing_style_id != style_id:
            raise NotFoundError(
                f"version {version_id} does not belong to style {style_id}",
                details={
                    "version_id": str(version_id),
                    "style_id": str(style_id),
                },
            )
        if style.current_version_id == version_id:
            raise ConflictError(
                f"version {version_id} is the current version of style "
                f"{style_id}; set a different version as current first",
                details={
                    "style_id": str(style_id),
                    "version_id": str(version_id),
                    "current_version_id": str(style.current_version_id),
                },
            )
        ref_count = await self._style_repo.count_tasks_referencing_version(version_id)
        if ref_count > 0:
            raise ConflictError(
                f"version {version_id} is referenced by {ref_count} task(s); "
                "task snapshots are immutable",
                details={
                    "version_id": str(version_id),
                    "task_count": ref_count,
                },
            )
        version_count = await self._style_repo.count_versions_for_style(style_id)
        if version_count <= 1:
            # After this delete, the style would have ZERO versions, but
            # ``current_version_id`` is non-null — invariant violation
            # since the pointer would dangle. Refuse.
            raise ConflictError(
                f"style {style_id} has only one version; cannot delete the "
                "last remaining version (would leave the style's current "
                "pointer dangling)",
                details={
                    "style_id": str(style_id),
                    "version_count": version_count,
                },
            )


__all__ = [
    "CreateVersionCommand",
    "CreateVersionHandler",
    "ListVersionsQuery",
    "ListVersionsHandler",
    "SetCurrentVersionCommand",
    "SetCurrentVersionHandler",
    "DeleteVersionCommand",
    "DeleteVersionHandler",
]  # dataclasses listed above cover the original ``style_versions`` import surface used by tests.