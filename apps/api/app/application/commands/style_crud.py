"""Style CRUD commands (US2 / FR-003 / FR-004) — 2026-07-29 reversal.

  * CreateStyleCommand      — allocates a WritingStyle + its initial MANUAL
                             version (atomic: both rows in one transaction).
  * UpdateStyleCommand      — ``name`` does an in-place rename on the group
                             row. ``description`` is sugar over the version-
                             create service: PATCH a new ``source='MANUAL'``
                             version and set it current in the same call.
                             Editing a style through PATCH is therefore
                             identical to "AI optimize → suggested_description
                             → confirm" semantically — both produce a version
                             row the rest of the system treats identically.
                             Past tasks that pinned the previous version keep
                             their snapshot (the version row is immutable).
  * DeleteStyleCommand      — refuses while ANY task references the style
                             (any of its versions). Otherwise cascades
                             versions via ``ON DELETE CASCADE``.

Each handler composes the application-layer primitives — it does not own a
transaction boundary; the surrounding ``get_session()`` dependency does.
Domain events are emitted onto the aggregate and pulled by the route layer
for downstream side-effects (audit log, WS broadcast).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.shared.errors import ConflictError, NotFoundError, ValidationError
from app.domain.style.style import (
    StyleCreatedEvent,
    StyleDeletedEvent,
    StyleUpdatedEvent,
    StyleVersion,
    StyleVersionCreatedEvent,
    StyleCurrentVersionChangedEvent,
    WritingStyle,
)


# =====================================================================
# Create
# =====================================================================


@dataclass
class CreateStyleCommand:
    name: str
    description: str = ""
    owner_id: uuid.UUID | None = None
    version_label: str | None = None


class CreateStyleHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: CreateStyleCommand) -> WritingStyle:
        if not cmd.name or len(cmd.name) > 120:
            raise ValidationError(
                "name must be 1..120 chars",
                details={"length": len(cmd.name) if cmd.name else 0},
            )
        if not cmd.description:
            # StyleVersion's __post_init__ no longer enforces non-empty
            # (Step 4), but a brand-new style with no description is a UX
            # trap — the drafter then has no style influence on its first
            # task. Catch here so the route returns 422 with an actionable
            # message instead of silently storing "".
            raise ValidationError(
                "description must be non-empty for a new style",
                details={"length": len(cmd.description)},
            )

        style = WritingStyle(
            name=cmd.name,
            owner_id=cmd.owner_id or uuid.uuid4(),
        )

        await self._style_repo.add_style(style)

        # Same transaction: create the initial MANUAL version and point
        # the style at it. The repo's ``set_current_version`` uses a
        # guarded UPDATE that also asserts the version belongs to the
        # style — so if add_version succeeded, set_current_version WILL
        # succeed too. We do it explicitly rather than via an implicit
        # "first version becomes current" rule for clarity in audits.
        initial = StyleVersion(
            writing_style_id=style.id,
            description=cmd.description,
            source="MANUAL",
            version_label=cmd.version_label,
            created_by=cmd.owner_id,
        )
        await self._style_repo.add_version(initial)
        await self._style_repo.set_current_version(style.id, initial.id)

        # Reflect the change in-memory so the returned WritingStyle carries
        # the pointer for the route layer's response shape.
        style.current_version_id = initial.id

        style.record_event(
            StyleCreatedEvent(
                style_id=style.id,
                owner_id=style.owner_id,
                name=style.name,
                initial_version_id=initial.id,
            )
        )
        style.record_event(
            StyleVersionCreatedEvent(
                style_id=style.id,
                version_id=initial.id,
                source="MANUAL",
                version_label=initial.version_label,
            )
        )
        style.record_event(
            StyleCurrentVersionChangedEvent(
                style_id=style.id,
                new_version_id=initial.id,
            )
        )
        return style


# =====================================================================
# Update
# =====================================================================


@dataclass
class UpdateStyleCommand:
    style_id: uuid.UUID
    name: str | None = None
    # ``description`` is sugar: PATCH with description creates a new
    # ``source='MANUAL'`` version and sets it current. ``version_label``
    # lets the user tag the produced version (e.g. "tone pass 2").
    description: str | None = None
    version_label: str | None = None
    # Whether to also set the new version as the style's current pointer.
    # Default ``True`` per UX (every manual edit becomes the preferred
    # style); pass ``False`` to keep an old version as current while still
    # recording this draft. Currently exposed only via the version-CRU DTO
    # in Step 8; the existing PATCH form always uses ``True``.
    set_as_current: bool = True


class UpdateStyleHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(
        self, cmd: UpdateStyleCommand
    ) -> tuple[WritingStyle, StyleVersion | None]:
        """Returns ``(style, new_version_or_None)`` so the route can show
        the just-created version in the response.

        ``new_version`` is None when the call only updated ``name``.
        """
        style = await self._style_repo.get_style(cmd.style_id)
        if style is None:
            raise NotFoundError(
                f"style {cmd.style_id} not found",
                details={"style_id": str(cmd.style_id)},
            )

        changed: list[str] = []
        if cmd.name is not None and cmd.name != style.name:
            await self._style_repo.rename_style(style.id, cmd.name)
            style.name = cmd.name
            changed.append("name")

        new_version: StyleVersion | None = None
        if cmd.description is not None:
            # Sugar path: create a MANUAL version. We do NOT short-circuit
            # on description-unchanged — the user explicitly asked to record
            # a new version, so we honour the intent (even if the text
            # matches the current version verbatim). This keeps audit
            # history honest: every PATCH with description creates a row.
            if cmd.version_label is not None and len(cmd.version_label) > 40:
                raise ValidationError(
                    "version_label must be <= 40 chars",
                    details={"length": len(cmd.version_label)},
                )
            new_version = StyleVersion(
                writing_style_id=style.id,
                description=cmd.description,
                source="MANUAL",
                version_label=cmd.version_label,
            )
            await self._style_repo.add_version(new_version)
            if cmd.set_as_current:
                ok = await self._style_repo.set_current_version(
                    style.id, new_version.id
                )
                if not ok:
                    # Should be impossible (we just added the version in
                    # this same transaction), but defensively refuse
                    # rather than silently leaving the pointer stale.
                    raise ConflictError(
                        f"failed to set current version {new_version.id} "
                        f"on style {style.id}",
                        details={
                            "style_id": str(style.id),
                            "version_id": str(new_version.id),
                        },
                    )
                style.current_version_id = new_version.id
                style.record_event(
                    StyleCurrentVersionChangedEvent(
                        style_id=style.id,
                        new_version_id=new_version.id,
                    )
                )
            style.record_event(
                StyleVersionCreatedEvent(
                    style_id=style.id,
                    version_id=new_version.id,
                    source="MANUAL",
                    version_label=new_version.version_label,
                )
            )
            changed.append("description")

        if not changed:
            # No-op writes are still 200 OK; nothing to persist, no
            # events. Return the existing style so the route can render
            # its current state.
            return style, None

        style.record_event(
            StyleUpdatedEvent(
                style_id=style.id,
                changed_fields=tuple(changed),
            )
        )
        return style, new_version


# =====================================================================
# Delete
# =====================================================================


@dataclass
class DeleteStyleCommand:
    style_id: uuid.UUID


class DeleteStyleHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: DeleteStyleCommand) -> None:
        style = await self._style_repo.get_style(cmd.style_id)
        if style is None:
            raise NotFoundError(
                f"style {cmd.style_id} not found",
                details={"style_id": str(cmd.style_id)},
            )

        # FR-003 protection: once ANY version of this style is referenced
        # by an ArticleTask, the version snapshot is immutable for that
        # task's lifetime. The counting path goes through the
        # ``writing_style_versions`` join (see
        # ``StyleRepositoryImpl.count_tasks_referencing_style`` — the B2
        # silent-zero fix); without it, this guard would always pass and
        # the cascade in ``delete_style`` would later blow up at the
        # ``article_tasks.style_version_id`` FK → ``ForeignKeyViolation``
        # → 500.
        ref_count = await self._style_repo.count_tasks_referencing_style(cmd.style_id)
        if ref_count > 0:
            raise ConflictError(
                f"style {cmd.style_id} has {ref_count} task(s) referencing its versions; "
                "cannot delete while snapshots are in use",
                details={
                    "style_id": str(cmd.style_id),
                    "task_count": ref_count,
                },
            )

        await self._style_repo.delete_style(cmd.style_id)
        style.record_event(StyleDeletedEvent(style_id=style.id))


__all__ = [
    "CreateStyleCommand",
    "CreateStyleHandler",
    "UpdateStyleCommand",
    "UpdateStyleHandler",
    "DeleteStyleCommand",
    "DeleteStyleHandler",
]  # dataclasses listed above cover the original style_crud import surface used by tests.