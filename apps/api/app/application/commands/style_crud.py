"""Style CRUD commands (US2 / FR-003 / FR-004).

  * CreateStyleCommand      — allocates a WritingStyle and its initial version.
  * UpdateStyleCommand      — edits name / description without touching versions
                             (FR-003: the version chain is immutable).
  * DeleteStyleCommand      — refuses while any version is referenced by an
                             ArticleTask, otherwise cascades versions + proposals.

Each command is a thin orchestration layer over the StyleRepository port.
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
    WritingStyle,
)


@dataclass
class CreateStyleCommand:
    name: str
    description: str = ""
    owner_id: uuid.UUID | None = None


class CreateStyleHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: CreateStyleCommand) -> WritingStyle:
        if not cmd.name or len(cmd.name) > 120:
            raise ValidationError(
                "name must be 1..120 chars",
                details={"length": len(cmd.name) if cmd.name else 0},
            )

        style = WritingStyle(
            name=cmd.name,
            description=cmd.description,
            owner_id=cmd.owner_id or uuid.uuid4(),
        )

        await self._style_repo.add_style(style)

        style.record_event(
            StyleCreatedEvent(
                style_id=style.id,
                owner_id=style.owner_id,
                name=style.name,
            )
        )
        return style


@dataclass
class UpdateStyleCommand:
    style_id: uuid.UUID
    name: str | None = None
    description: str | None = None


class UpdateStyleHandler:
    def __init__(self, style_repo) -> None:
        self._style_repo = style_repo

    async def handle(self, cmd: UpdateStyleCommand) -> WritingStyle:
        style = await self._style_repo.get_style(cmd.style_id)
        if style is None:
            raise NotFoundError(
                f"style {cmd.style_id} not found",
                details={"style_id": str(cmd.style_id)},
            )

        changed: list[str] = []
        if cmd.name is not None and cmd.name != style.name:
            style.rename(cmd.name)  # domain validates 1..120 chars
            changed.append("name")
        if cmd.description is not None and cmd.description != style.description:
            style.set_description(cmd.description)
            changed.append("description")

        if not changed:
            # No-op writes are still 200 OK; nothing to persist.
            return style

        await self._style_repo.update_style(style)
        style.record_event(
            StyleUpdatedEvent(
                style_id=style.id,
                changed_fields=tuple(changed),
            )
        )
        return style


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

        # FR-003 protection: once a style version is referenced by an
        # ArticleTask, the snapshot is immutable for that task's lifetime.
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