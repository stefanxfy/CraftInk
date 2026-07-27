"""Review entity (D-08 scoring rules).

Boundary semantics — closed-right intervals:
    [90, 100] → APPROVE
    [60, 89]  → REQUEST_REWORK
    [0,  59]  → must REQUEST_REWORK
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from app.domain.shared.aggregate import AggregateRoot
from app.domain.shared.errors import ScoreOutOfRange, ValidationError
from app.domain.task.snapshots import ValueObject


@dataclass(frozen=True)
class RatingDetail(ValueObject):
    factuality: int = 0
    style_match: int = 0
    readability: int = 0
    extra: dict[str, int] = field(default_factory=dict)


def decide_review(score: int) -> str:
    if not isinstance(score, int) or not (0 <= score <= 100):
        raise ScoreOutOfRange(f"score must be in 0..100 (got {score})")
    if score >= 90:
        return "APPROVE"
    return "REQUEST_REWORK"


def is_pass_threshold(score: int, threshold: int = 90) -> bool:
    if not 0 <= score <= 100:
        return False
    return score >= threshold


@dataclass
class Review(AggregateRoot):
    article_version_id: uuid.UUID
    reviewer_id: uuid.UUID
    score: int
    comment: str = ""
    rating_detail: dict[str, Any] = field(default_factory=dict)
    decision: str = ""
    rework_suggestion: str | None = None
    requested_reflection_rounds: int | None = None

    def __post_init__(self) -> None:
        if not (0 <= self.score <= 100):
            raise ScoreOutOfRange(f"score must be in 0..100 (got {self.score})")
        if self.rating_detail is None:
            self.rating_detail = {}
        if not self.decision:
            self.decision = decide_review(self.score)

    @property
    def is_pass(self) -> bool:
        return self.decision == "APPROVE"

    @property
    def must_rework(self) -> bool:
        return self.score < 60

    def with_rework_plan(self, suggestion: str, requested_rounds: int) -> None:
        if self.decision != "REQUEST_REWORK":
            raise ValidationError("cannot set rework plan on APPROVE review")
        self.rework_suggestion = suggestion
        if requested_rounds is not None:
            if not 1 <= requested_rounds <= 5:
                raise ValidationError("requested_reflection_rounds must be 1..5")
            self.requested_reflection_rounds = requested_rounds
