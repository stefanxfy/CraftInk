"""ReflectionRound entity + AI self-scoring utilities (FR-012)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from app.domain.shared.aggregate import AggregateRoot
from app.domain.task.review import is_pass_threshold


@dataclass
class ReflectionRound(AggregateRoot):
    run_id: uuid.UUID
    round_index: int
    article_version_id: uuid.UUID | None = None
    issues: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    rewrite_summary: str = ""
    ai_score: int | None = None
    reflection_summary: str = ""
    needs_optimization: bool = True

    def __post_init__(self) -> None:
        if self.round_index < 1:
            raise ValueError("round_index must be >= 1")
        if self.ai_score is not None and not (0 <= self.ai_score <= 100):
            raise ValueError(f"ai_score must be 0..100 (got {self.ai_score})")

    @property
    def clears_pass_threshold(self) -> bool:
        return self.ai_score is not None and is_pass_threshold(self.ai_score)
