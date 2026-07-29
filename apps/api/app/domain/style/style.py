"""Style aggregate + version aggregate (US2 + FR-003, reversed 2026-07-29).

Design (2026-07-29 reversal): a writing style is a **group** with 1..N
``StyleVersion`` rows. The ``WritingStyle`` aggregate holds metadata
(``name``, ``owner_id``) plus a ``current_version_id`` pointer; the actual
``description`` lives on the ``StyleVersion`` row it points at. Manual
edits through ``UpdateStyleHandler`` now create a new ``source='MANUAL'``
version and set it current in one transaction — version history is
preserved for free, and the ``PATCH /styles/{id}`` description field
becomes sugar over the version-create service.

Why the reversal? The 2026-07-24 deversion collapsed versions into a
single mutable row to fix the **dual-source-of-truth bug**: the old
``UpdateStyleHandler`` wrote ``WritingStyle.description`` while the
drafting pipeline read ``StyleVersion.description``, so edits never
reached the LLM. That bug is now eliminated *structurally*:
``article_tasks.style_version_id`` points directly at the version row
the drafter reads, so there is no second description field to drift
out of sync.

Domain invariants:
  * ``WritingStyle.rename`` validates name length (1..120).
  * ``WritingStyle.set_current_version`` is the sanctioned mutator for
    the current-version pointer; it does NOT touch the version table
    (the version-create handler is the single writer for ``StyleVersion``).
  * A ``WritingStyle`` must always have ≥ 1 version row. This is enforced
    at the repository layer (``delete_version`` refuses the last remaining
    version) and the migration layer (``writing_styles.current_version_id``
    is backfilled and asserted non-NULL before the FK is repointed).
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
    initial_version_id: uuid.UUID = field(default_factory=uuid.uuid4)


@dataclass(frozen=True)
class StyleUpdatedEvent(DomainEvent):
    event_type: ClassVar[str] = "style.updated"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)
    changed_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class StyleDeletedEvent(DomainEvent):
    event_type: ClassVar[str] = "style.deleted"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)


@dataclass(frozen=True)
class StyleVersionCreatedEvent(DomainEvent):
    event_type: ClassVar[str] = "style.version.created"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)
    version_id: uuid.UUID = field(default_factory=uuid.uuid4)
    source: str = "MANUAL"
    version_label: str | None = None


@dataclass(frozen=True)
class StyleCurrentVersionChangedEvent(DomainEvent):
    event_type: ClassVar[str] = "style.version.current_changed"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)
    new_version_id: uuid.UUID = field(default_factory=uuid.uuid4)


@dataclass(frozen=True)
class StyleVersionDeletedEvent(DomainEvent):
    event_type: ClassVar[str] = "style.version.deleted"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)
    version_id: uuid.UUID = field(default_factory=uuid.uuid4)


# =====================================================================
# Value objects
# =====================================================================


@dataclass(frozen=True)
class StyleDescription(ValueObject):
    """Free-form writing-style description.

    The LLM emits a natural-language / Markdown style profile (the
    ``prompt.extract_style.system`` and ``prompt.optimize_style.system``
    prompts are admin-editable and may ask for a rich multi-dimension
    report). We carry it verbatim in ``raw`` and inject the whole string
    into the drafting system message via :meth:`as_prompt`.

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
# Aggregates
# =====================================================================


@dataclass(kw_only=True)
class WritingStyle(AggregateRoot):
    """A named writing style group with 1..N versions.

    Holds *metadata* only (``name`` / ``owner_id`` / ``current_version_id``);
    the actual ``description`` lives on the ``StyleVersion`` row pointed at
    by ``current_version_id``. ``name`` is shared by all versions in the
    group (so renaming the style is one write, not N); the drafter reads
    the description from the current version.

    The pointer is **not** a domain FK — there is no DB-level FK constraint
    on ``writing_styles.current_version_id``. Integrity is enforced at the
    repository layer via a guarded UPDATE that verifies membership in the
    same statement. See ``StyleRepository.set_current_version`` for the
    single write path.
    """

    name: str = ""
    owner_id: uuid.UUID = field(default_factory=uuid.uuid4)
    current_version_id: uuid.UUID | None = None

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

    def set_current_version(self, version_id: uuid.UUID) -> None:
        """Pointer-only mutator. Does NOT touch the version table.

        Membership verification (``version_id`` belongs to this style) is
        done by the repository in the same SQL statement that writes this
        value, so a missing or foreign version is rejected atomically.
        See ``StyleRepository.set_current_version``.
        """
        self.current_version_id = version_id


# Allowed source values for ``StyleVersion.source``. Kept here so the
# domain is the single source of truth and the DB CHECK constraint can
# mirror it via the migration's ``server_default`` text literal.
ALLOWED_VERSION_SOURCES: frozenset[str] = frozenset({"MANUAL", "AI", "EXTRACTED"})


@dataclass(kw_only=True)
class StyleVersion(AggregateRoot):
    """A single version of a ``WritingStyle``'s description.

    Created on style-create (MANUAL) or via the AI Optimize flow (AI) or
    via the extract-style-from-materials flow (EXTRACTED). The
    ``WritingStyle.current_version_id`` pointer decides which version the
    drafter reads; the rest are dormant candidates.

    ``writing_style_id`` is the FK back to the parent style. The parent
    style's deletion cascades (DB-level ON DELETE CASCADE), so deleting a
    style wipes its versions; ``DeleteStyleHandler`` enforces the
    task-reference guard at the application layer to keep that cascade
    safe.
    """

    writing_style_id: uuid.UUID = field(default_factory=uuid.uuid4)
    description: str = ""
    source: str = "MANUAL"
    version_label: str | None = None
    created_by: uuid.UUID | None = None

    def __post_init__(self) -> None:
        # Note: ``description`` is intentionally NOT enforced non-empty here.
        # Three cases where an empty-string description appears legitimately:
        #   1. Migration 0014 backfills a version row from a pre-existing
        #      style whose ``description`` was NULL → ``COALESCE('', '').
        #   2. The handler may store an empty placeholder so the user can
        #      preview the description-edit modal without first typing.
        #   3. The drafter tolerates an empty string (no style influence)
        #      rather than crashing. We let the UI/handlers surface "this
        #      needs a description" rather than the domain raising at
        #      hydration time.
        if self.source not in ALLOWED_VERSION_SOURCES:
            raise ValidationError(
                f"source must be one of {sorted(ALLOWED_VERSION_SOURCES)}",
                details={"received": self.source},
            )
        if self.version_label is not None and len(self.version_label) > 40:
            raise ValidationError(
                "version_label must be <= 40 chars",
                details={"length": len(self.version_label)},
            )