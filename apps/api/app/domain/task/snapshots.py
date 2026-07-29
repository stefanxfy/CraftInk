"""LLM provider snapshot.

The old `StyleSnapshot` value object was removed in the 2026-07-24
deversion. The 2026-07-29 reversal brought the version chain BACK, but
it does NOT restore ``StyleSnapshot`` here: per-task style snapshots now
live as a concrete ``writing_style_versions`` row that the task pins
directly (``article_tasks.style_version_id``). That version row IS the
immutable snapshot — the drafter reads it verbatim, and it never changes
even if the style's ``current_version_id`` pointer later flips. So
there is still no in-memory ``StyleSnapshot`` value object to carry;
only the LLM provider snapshot remains, also immutable per task.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.shared.aggregate import ValueObject


@dataclass(frozen=True)
class LlmProviderSnapshot(ValueObject):
    provider_config_id: uuid.UUID
    display_name: str
    base_url: str
    model_name: str
    temperature: float
    max_tokens: int

    def masked(self) -> "LlmProviderSnapshot":
        """Return a snapshot safe to surface to frontends (no key, no extra)."""
        return self
