"""UsageMetric — token + latency aggregation for a single run."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from app.domain.shared.aggregate import AggregateRoot


@dataclass
class UsageMetric(AggregateRoot):
    run_id: uuid.UUID
    provider_name: str = ""
    model_name: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    elapsed_ms: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.total_tokens == 0:
            self.total_tokens = self.prompt_tokens + self.completion_tokens
        for name in ("prompt_tokens", "completion_tokens", "total_tokens", "elapsed_ms"):
            value = getattr(self, name)
            if value < 0:
                raise ValueError(f"{name} must be non-negative (got {value})")

    def normalize(self) -> None:
        # Per FR-024: collapse provider-specific quirks into canonical shape.
        if self.total_tokens < self.prompt_tokens + self.completion_tokens:
            self.total_tokens = self.prompt_tokens + self.completion_tokens

    def add(self, other: "UsageMetric") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        self.elapsed_ms += other.elapsed_ms
        self.normalize()

    def as_dict(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "elapsed_ms": self.elapsed_ms,
        }
