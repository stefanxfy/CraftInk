"""HTTP DTOs for the style module (US2).

Snake-case fields per the OpenAPI contract; we always build DTOs via explicit
construction in the route helpers, so these stay plain BaseModels.

Revised 2026-07: the version chain and optimization-proposal features were
removed — a style is one mutable row, so the DTO surface is just the style
itself (list + detail) plus the extract-style LLM call.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


# =====================================================================
# Request bodies
# =====================================================================


class CreateStyleBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=10_000)
    owner_id: Optional[uuid.UUID] = None


class UpdateStyleBody(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = Field(default=None, max_length=10_000)


class ExtractStyleBody(BaseModel):
    """Matches `contracts/openapi.md` §POST /v1/styles/extract.

    The caller passes a list of knowledge-base material ids; the route handler
    resolves each id to its chunks (concatenated by ``ordinal``) and feeds the
    resulting texts to the LLM. Resolving server-side keeps the request body
    small (uuid list instead of multi-megabyte Markdown payloads) and lets us
    enforce the READY-status contract at one place.

    ``name`` / ``owner_id`` / ``user_hint`` remain MVP-internal fields so the
    persisted record can carry a human-given name; the contract's
    "suggested_name" response is computed from the LLM-derived name when
    ``name`` is not given.

    ``provider_id`` lets the caller override the default-provider selection
    (which today is "first active LlmProviderConfig by created_at"). When
    omitted, the route falls through to ``LlmProviderFactory.create_default``.

    ``enable_thinking`` controls the GLM-family thinking toggle. Tri-state:
    ``None`` (default) sends no ``thinking`` field (model default), ``True``
    forces ``{"type":"enabled"}``, ``False`` forces ``{"type":"disabled"}``.
    The UI only surfaces this when a provider is explicitly chosen, so the
    default-provider path keeps model-default behavior.
    """

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    material_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)
    user_hint: str = Field(default="", max_length=2_000)
    owner_id: Optional[uuid.UUID] = None
    provider_id: Optional[uuid.UUID] = None
    enable_thinking: Optional[bool] = None


# =====================================================================
# Response shapes (snake_case + ISO 8601 timestamps)
# =====================================================================


class WritingStyleDto(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    owner_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class StyleDetailDto(WritingStyleDto):
    pass


class StyleListResponseDto(BaseModel):
    data: list[WritingStyleDto]
    meta: dict = Field(default_factory=dict)


class StyleDetailResponseDto(BaseModel):
    data: StyleDetailDto


class ExtractStyleResponseDto(BaseModel):
    """Mirrors `contracts/openapi.md` §POST /v1/styles/extract response."""

    suggested_name: str
    description: str


class ExtractStyleResponseEnvelopeDto(BaseModel):
    data: ExtractStyleResponseDto
