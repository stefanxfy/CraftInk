"""LLM provider snapshot.

The old `StyleSnapshot` value object was removed with the version chain
(2026-07): styles are now a single mutable row referenced by `style_id`, so
there is no per-task style snapshot to carry. Only the LLM provider snapshot
remains — it is still immutable per task.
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
