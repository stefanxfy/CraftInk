"""Shared domain primitives."""
from app.domain.shared.errors import (
    AggregateRoot,
    ConflictError,
    DomainError,
    DomainEvent,
    ExternalDependencyError,
    IllegalStateTransition,
    NotFoundError,
    ScoreOutOfRange,
    SecurityError,
    ValidationError,
    ValueObject,
    WebFetchChallengeError,
)

__all__ = [
    "AggregateRoot",
    "ConflictError",
    "DomainError",
    "DomainEvent",
    "ExternalDependencyError",
    "IllegalStateTransition",
    "NotFoundError",
    "ScoreOutOfRange",
    "SecurityError",
    "ValidationError",
    "ValueObject",
    "WebFetchChallengeError",
]
