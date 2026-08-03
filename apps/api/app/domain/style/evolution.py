"""Style evolution proposal aggregate (self-evolving writing style).

A proposal is the artefact produced by ONE human-triggered style diagnosis
(see ``docs/style-self-evolution-design.md``). It doubles as the style's
"evolution memory": future diagnoses read a style's recent proposals (via
``recent_for_style``) so the LLM doesn't re-suggest already-rejected
directions — the style gets more accurate with use.

One row per diagnosis. ``root_cause=STYLE`` carries a dormant ``source='AI'``
``StyleVersion`` candidate (``proposed_version_id``); ``NON_STYLE`` /
``PARSE_FAILED`` carry no candidate (the diagnosis said "don't touch the
style" or the LLM could not emit a valid tool-call).

Lifecycle: ``PENDING`` → (``ACCEPTED`` | ``ACCEPTED_EDITED`` | ``REJECTED``),
all terminal. The per-task-feedback → cross-task-rule promotion ALWAYS goes
through this human gate; the AI never auto-flips a version to current.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import ClassVar

from app.domain.shared.aggregate import AggregateRoot, DomainEvent
from app.domain.shared.errors import ValidationError


# Root-cause classification (forced attribution, §5). PARSE_FAILED is the
# degradation value when ``invoke_structured`` cannot extract a valid
# ``DiagnoseStyle`` tool-call even after retries — keeping it in the domain
# set lets a proposal row carry the un-parseable diagnosis for human review
# instead of being silently dropped.
ALLOWED_ROOT_CAUSES: frozenset[str] = frozenset({"STYLE", "NON_STYLE", "PARSE_FAILED"})

# Proposal status machine. PENDING is the only non-terminal state.
ALLOWED_PROPOSAL_STATUS: frozenset[str] = frozenset(
    {"PENDING", "ACCEPTED", "ACCEPTED_EDITED", "REJECTED"}
)

_TERMINAL_STATUSES: frozenset[str] = frozenset({"ACCEPTED", "ACCEPTED_EDITED", "REJECTED"})


# =====================================================================
# Domain events
# =====================================================================


@dataclass(frozen=True)
class StyleEvolutionProposalCreatedEvent(DomainEvent):
    """Emitted by the diagnose task once a proposal row is persisted."""

    event_type: ClassVar[str] = "style.evolution.proposal_created"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)
    proposal_id: uuid.UUID = field(default_factory=uuid.uuid4)
    root_cause: str = "NON_STYLE"
    proposed_version_id: uuid.UUID | None = None


@dataclass(frozen=True)
class StyleEvolutionDecidedEvent(DomainEvent):
    """Emitted when a human accepts / edits / rejects a proposal."""

    event_type: ClassVar[str] = "style.evolution.decided"

    style_id: uuid.UUID = field(default_factory=uuid.uuid4)
    proposal_id: uuid.UUID = field(default_factory=uuid.uuid4)
    status: str = "REJECTED"
    decided_by: uuid.UUID | None = None


# =====================================================================
# Aggregate
# =====================================================================


@dataclass(kw_only=True)
class StyleEvolutionProposal(AggregateRoot):
    """One diagnosis + its human verdict. Doubles as evolution memory.

    ``triggered_by_*`` are immutable audit snapshots (no DB FK) so the
    memory survives source-row changes; ``style_id`` cascades on style
    delete. ``proposed_version_id`` has no DB FK because REJECT deletes the
    dormant candidate (§7) and a FK would block that delete.
    """

    style_id: uuid.UUID
    triggered_by_task_id: uuid.UUID
    triggered_by_review_id: uuid.UUID
    triggered_by_version_id: uuid.UUID
    # Human-selected paragraph anchors (() = full text). Persisted for audit
    # + so the memory can recall which paragraphs a past diagnosis targeted.
    triggered_paragraph_ids: tuple[str, ...] = ()

    root_cause: str = "NON_STYLE"
    diagnosis_report: str = ""
    # STYLE: dormant source='AI' candidate version id.
    # NON_STYLE / PARSE_FAILED: None.
    proposed_version_id: uuid.UUID | None = None
    # The WritingStyleVersion whose ``description`` was used as the diagnosis
    # BASELINE (the version the human picked in the rework modal, falling
    # back to ``task.style_version_id``). Audit snapshot, no FK — survives
    # version deletes. DISTINCT from ``triggered_by_version_id`` which is the
    # ArticleVersion that was diagnosed. See AC-14 / design §6.2.
    diagnose_base_style_version_id: uuid.UUID | None = None

    status: str = "PENDING"
    decision_note: str | None = None
    decided_by: uuid.UUID | None = None
    decided_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.root_cause not in ALLOWED_ROOT_CAUSES:
            raise ValidationError(
                f"root_cause must be one of {sorted(ALLOWED_ROOT_CAUSES)}",
                details={"received": self.root_cause},
            )
        if self.status not in ALLOWED_PROPOSAL_STATUS:
            raise ValidationError(
                f"status must be one of {sorted(ALLOWED_PROPOSAL_STATUS)}",
                details={"received": self.status},
            )
        # STYLE must carry a candidate; NON_STYLE / PARSE_FAILED must not.
        if self.root_cause == "STYLE" and self.proposed_version_id is None:
            raise ValidationError(
                "root_cause=STYLE proposal must carry a proposed_version_id",
                details={"root_cause": self.root_cause},
            )
        if (
            self.root_cause in {"NON_STYLE", "PARSE_FAILED"}
            and self.proposed_version_id is not None
        ):
            raise ValidationError(
                f"root_cause={self.root_cause} proposal must not carry a "
                "candidate version",
                details={"root_cause": self.root_cause},
            )

    @property
    def is_terminal(self) -> bool:
        return self.status in _TERMINAL_STATUSES

    @property
    def is_pending(self) -> bool:
        return self.status == "PENDING"

    # ----- status transitions (PENDING → terminal) -----

    def _assert_pending(self) -> None:
        if self.status != "PENDING":
            raise ValidationError(
                f"proposal in status {self.status} is terminal; cannot decide",
                details={"proposal_id": str(self.id), "status": self.status},
            )

    def accept(
        self, *, decided_by: uuid.UUID, decision_note: str | None = None
    ) -> None:
        """Recognise the diagnosis + candidate. Caller flips the candidate
        to current (``SetCurrentVersionHandler``) in the same transaction."""
        self._assert_pending()
        if self.root_cause != "STYLE" or self.proposed_version_id is None:
            raise ValidationError(
                "only root_cause=STYLE proposals with a candidate can be accepted",
                details={"root_cause": self.root_cause},
            )
        self._decide("ACCEPTED", decided_by=decided_by, decision_note=decision_note)

    def accept_edited(
        self, *, decided_by: uuid.UUID, decision_note: str | None = None
    ) -> None:
        """Diagnosis OK but the description was edited. Caller creates a
        fresh version from the edited text and sets it current."""
        self._assert_pending()
        if self.root_cause != "STYLE":
            raise ValidationError(
                "only root_cause=STYLE proposals can be accepted-edited",
                details={"root_cause": self.root_cause},
            )
        self._decide(
            "ACCEPTED_EDITED", decided_by=decided_by, decision_note=decision_note
        )

    def reject(self, *, decided_by: uuid.UUID, decision_note: str) -> None:
        """Reject the diagnosis. ``decision_note`` is REQUIRED — it feeds the
        evolution memory so the same direction isn't re-suggested."""
        self._assert_pending()
        if not decision_note or not decision_note.strip():
            raise ValidationError(
                "reject requires a non-empty decision_note "
                "(feeds evolution memory)",
                details={"proposal_id": str(self.id)},
            )
        self._decide("REJECTED", decided_by=decided_by, decision_note=decision_note)

    def _decide(
        self,
        status: str,
        *,
        decided_by: uuid.UUID,
        decision_note: str | None,
    ) -> None:
        self.status = status
        self.decision_note = decision_note
        self.decided_by = decided_by
        self.decided_at = datetime.now(UTC)
        self.record_event(
            StyleEvolutionDecidedEvent(
                style_id=self.style_id,
                proposal_id=self.id,
                status=status,
                decided_by=decided_by,
            )
        )
