"""HTTP DTOs for the style module (US2 + 2026-07-29 reversal).

Snake-case fields per the OpenAPI contract; we always build DTOs via
explicit construction in the route helpers, so these stay plain
BaseModels.

2026-07-29 reversal: ``WritingStyleDto`` no longer carries ``description``
— that lives on ``WritingStyleVersionDto``. ``StyleDetailDto`` extends
the group DTO with an optional ``current_version`` snapshot populated by
the route layer via ``get_current_version``. The list endpoint returns
the group DTO only (no per-row JOIN), so a frontend that wants the
description dives into the detail endpoint or lists versions separately.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

VersionSource = Literal["MANUAL", "AI", "EXTRACTED"]


# =====================================================================
# Request bodies
# =====================================================================


class CreateStyleBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=10_000)
    version_label: Optional[str] = Field(default=None, max_length=40)
    owner_id: Optional[uuid.UUID] = None


class UpdateStyleBody(BaseModel):
    """``description`` is sugar: a PATCH with description creates a new
    MANUAL version (per plan decision #5). The frontend either renames
    (only ``name``) or describes (only ``description``) — passing both
    is allowed but rare.
    """

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, min_length=1, max_length=10_000)
    version_label: Optional[str] = Field(default=None, max_length=40)
    set_as_current: bool = Field(default=True)


class CreateVersionBody(BaseModel):
    """POST /v1/styles/{style_id}/versions — materialise a new version row."""

    description: str = Field(min_length=1, max_length=10_000)
    source: VersionSource = Field(default="MANUAL")
    version_label: Optional[str] = Field(default=None, max_length=40)
    # Whether to also set this version as the style's current pointer.
    # Defaults to True (per plan decision #6); the AI-optimize preview passes
    # the user's checkbox value here.
    set_as_current: bool = Field(default=True)


class ExtractStyleBody(BaseModel):
    """Matches `contracts/openapi.md` §POST /v1/styles/extract.

    The caller passes a list of knowledge-base material ids; the route
    handler resolves each id to its chunks (concatenated by ``ordinal``)
    and feeds the resulting texts to the LLM. Resolving server-side keeps
    the request body small (uuid list instead of multi-megabyte Markdown
    payloads) and lets us enforce the READY-status contract at one place.

    ``name`` / ``owner_id`` / ``user_hint`` remain MVP-internal fields so
    the persisted record can carry a human-given name; the contract's
    "suggested_name" response is computed from the LLM-derived name when
    ``name`` is not given.

    ``provider_id`` lets the caller override the default-provider
    selection (which today is "first active LlmProviderConfig by
    created_at"). When omitted, the route falls through to
    ``LlmProviderFactory.create_default``.

    ``enable_thinking`` controls the GLM-family thinking toggle.
    Tri-state: ``None`` (default) sends no ``thinking`` field (model
    default), ``True`` forces ``{"type":"enabled"}``, ``False`` forces
    ``{"type":"disabled"}``. The UI only surfaces this when a provider
    is explicitly chosen, so the default-provider path keeps
    model-default behavior.
    """

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    material_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)
    user_hint: str = Field(default="", max_length=2_000)
    owner_id: Optional[uuid.UUID] = None
    provider_id: Optional[uuid.UUID] = None
    enable_thinking: Optional[bool] = None


class OptimizeStyleBody(BaseModel):
    """POST /v1/styles/{style_id}/optimize — pure LLM call, no persist.

    The frontend passes the user's free-form hint + the same LLM
    provider selector fields used by ``ExtractStyleBody``. The handler
    returns ``suggested_description``; the caller persists it via
    ``POST /v1/styles/{style_id}/versions`` (which honours
    ``set_as_current``). Mirrors the extract-style pattern (no
    dual-write at this stage).
    """

    user_input_text: str = Field(min_length=1, max_length=4_000)
    provider_id: Optional[uuid.UUID] = None
    enable_thinking: Optional[bool] = None
    # Optional parameters threaded into the LLM call.
    max_tokens: int = Field(default=2048, ge=64, le=8192)


# =====================================================================
# Response shapes (snake_case + ISO 8601 timestamps)
# =====================================================================


class WritingStyleVersionDto(BaseModel):
    """A single version row — owns the description the drafter reads."""

    id: uuid.UUID
    writing_style_id: uuid.UUID
    description: str
    source: VersionSource
    version_label: Optional[str]
    created_at: datetime
    created_by: Optional[uuid.UUID]


class WritingStyleDto(BaseModel):
    """Style-group metadata. ``description`` no longer here."""

    id: uuid.UUID
    name: str
    owner_id: uuid.UUID
    current_version_id: Optional[uuid.UUID]
    created_at: datetime
    updated_at: datetime


class StyleDetailDto(WritingStyleDto):
    """Detail always hydrates the current version (rich snapshot per the
    AskUserQuestion answer). ``current_version`` is ``None`` only in the
    transient case where the style has NULL ``current_version_id`` —
    the route returns 409 in that path for create_task callers, but
    detail deliberately tolerates it to keep GET idempotent."""

    current_version: Optional[WritingStyleVersionDto] = None


class StyleListResponseDto(BaseModel):
    data: list[WritingStyleDto]
    meta: dict = Field(default_factory=dict)


class StyleDetailResponseDto(BaseModel):
    data: StyleDetailDto


class StyleVersionListResponseDto(BaseModel):
    """Ordered by ``created_at DESC`` — newest first, so the AI-optimized
    candidate is on top of the list."""

    data: list[WritingStyleVersionDto]


class StyleVersionDetailResponseDto(BaseModel):
    data: WritingStyleVersionDto


class SetCurrentVersionResponseDto(BaseModel):
    """Empty body-shape so the route can return a structured 200."""

    data: dict = Field(default_factory=dict)


class ExtractStyleResponseDto(BaseModel):
    """Mirrors `contracts/openapi.md` §POST /v1/styles/extract response."""

    suggested_name: str
    description: str


class ExtractStyleResponseEnvelopeDto(BaseModel):
    data: ExtractStyleResponseDto


class OptimizeStyleResponseDto(BaseModel):
    """Mirrors the inverse of the extract-style response. The candidate is
    NOT persisted — caller (frontend) inspects / edits then posts to
    ``POST /versions`` to commit."""

    suggested_description: str


class OptimizeStyleResponseEnvelopeDto(BaseModel):
    data: OptimizeStyleResponseDto


# =====================================================================
# Style evolution proposals (self-evolving style — P4)
# =====================================================================


class EvolutionProposalDto(BaseModel):
    """One diagnosis + its human verdict. ``proposed_version_id`` is the
    dormant ``source='AI'`` candidate (STYLE only); after REJECT the candidate
    row is deleted so this id dangles (no FK — reads tolerate ``None``)."""

    id: uuid.UUID
    style_id: uuid.UUID
    triggered_by_task_id: uuid.UUID
    triggered_by_review_id: uuid.UUID
    triggered_by_version_id: uuid.UUID
    triggered_paragraph_ids: list[str]
    root_cause: str
    diagnosis_report: str
    proposed_version_id: Optional[uuid.UUID]
    status: str
    decision_note: Optional[str]
    decided_by: Optional[uuid.UUID]
    decided_at: Optional[datetime]
    created_at: datetime


class EvolutionProposalListResponseDto(BaseModel):
    data: list[EvolutionProposalDto]
    meta: dict = Field(default_factory=dict)


class EvolutionProposalResponseDto(BaseModel):
    data: EvolutionProposalDto


class AcceptEditedProposalBody(BaseModel):
    """``accept-edited``: the human edited the candidate description. A fresh
    version is built from this text and set current."""

    description: str = Field(min_length=1, max_length=10_000)
    decision_note: Optional[str] = Field(default=None, max_length=2_000)


class RejectProposalBody(BaseModel):
    """``reject``: the reason is REQUIRED — it feeds the evolution memory so
    the same direction isn't re-suggested by future diagnoses."""

    reason: str = Field(min_length=1, max_length=2_000)