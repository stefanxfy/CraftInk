"""Style aggregate (US2 + FR-003, simplified 2026-07).

Design (revised): a writing style is a **single mutable row** — `name` +
`description`. There is NO version chain, NO immutable snapshot: editing the
description takes effect immediately for every task that references this style
(`ArticleTask.style_id`). The previous append-only `StyleVersion` snapshot
model was removed because the "edit style" path (`UpdateStyleHandler`) wrote
`WritingStyle.description` while the drafting pipeline read
`StyleVersion.description` — two isolated fields, so edits never reached the
LLM. Collapsing to one source of truth fixes that.

Domain invariants:
  * `WritingStyle.rename` / `set_description` are the only sanctioned mutators;
    both validate name length (1..120). `description` is free-form Markdown.
  * Aggregate identity + event recording come from `AggregateRoot`.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, ClassVar

from app.domain.shared.aggregate import (
    AggregateRoot,
    DomainEvent,
    ValueObject,
)
from app.domain.shared.errors import ValidationError


# =====================================================================
# Domain events
# =====================================================================


@dataclass(frozen=True)
class StyleCreatedEvent(DomainEvent):
    event_type: ClassVar[str] = "style.created"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)
    owner_id: uuid.UUID = field(default_factory=uuid.uuid4)
    name: str = ""


@dataclass(frozen=True)
class StyleUpdatedEvent(DomainEvent):
    event_type: ClassVar[str] = "style.updated"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)
    changed_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class StyleDeletedEvent(DomainEvent):
    event_type: ClassVar[str] = "style.deleted"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)


# =====================================================================
# Value objects
# =====================================================================


@dataclass(frozen=True)
class StyleDescription(ValueObject):
    """Free-form writing-style description.

    The LLM emits a natural-language / Markdown style profile (the
    ``prompt.extract_style.system`` prompt is admin-editable and may ask
    for a rich multi-dimension report). We carry it verbatim in ``raw``
    and inject the whole string into the drafting system message via
    :meth:`as_prompt`.

    The old structured fields (``tone`` / ``rhythm`` / ``structure`` /
    ``features``) were removed: the writing pipeline only ever consumed
    :meth:`as_prompt`'s joined string (see
    ``_state.build_system_message``), and forcing ``with_structured_output``
    JSON broke whenever an admin rewrote the system prompt to emit
    free-form Markdown — GLM honoured the prompt and ignored
    ``response_format=json_schema``, returning Markdown that failed to
    parse (the extract_style 422 regression). Carrying the whole text in
    ``raw`` is the single shape every consumer already supported
    (``as_prompt``'s former raw fallback).
    """

    raw: str = ""

    def as_prompt(self) -> str:
        return self.raw

    @classmethod
    def from_payload(cls, payload: "dict[str, Any] | str") -> "StyleDescription":
        """Accept a JSON object (``{"raw": "..."}``) or a bare string.

        Tolerates legacy keys gracefully so a payload shaped like the old
        structured object still loads (its ``raw`` is taken, the rest
        ignored) — keeps the value object forgiving across the migration.
        Raises ``ValidationError`` on anything else.
        """
        if isinstance(payload, str):
            return cls(raw=payload)
        if isinstance(payload, dict):
            return cls(raw=str(payload.get("raw", "")))
        raise ValidationError(
            "StyleDescription payload must be a string or JSON object",
            details={"received_type": type(payload).__name__},
        )

    def as_dict(self) -> dict[str, Any]:  # type: ignore[override]
        return {"raw": self.raw}


# =====================================================================
# Aggregate
# =====================================================================


@dataclass(kw_only=True)
class WritingStyle(AggregateRoot):
    """A named, mutable writing style (single row, no version chain).

    `description` is the single source of truth fed to the drafting LLM;
    editing it via `set_description` + `UpdateStyleHandler` takes effect
    for every task referencing this style.
    """

    name: str = ""
    description: str = ""
    owner_id: uuid.UUID = field(default_factory=uuid.uuid4)

    def __post_init__(self) -> None:
        if not self.name or len(self.name) > 120:
            raise ValidationError(
                "name must be 1..120 chars",
                details={"length": len(self.name) if self.name else 0},
            )

    def rename(self, new_name: str) -> None:
        if not new_name or len(new_name) > 120:
            raise ValidationError(
                "name must be 1..120 chars",
                details={"length": len(new_name) if new_name else 0},
            )
        self.name = new_name

    def set_description(self, new_description: str) -> None:
        self.description = new_description
