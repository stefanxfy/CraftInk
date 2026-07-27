# ruff: noqa: N818 — domain exceptions intentionally use domain-flavored names
#   (e.g. ``IllegalStateTransition``, ``ScoreOutOfRange``) rather than the
#   ``*Error`` suffix rule. Renaming them is a breaking change.
"""Domain-layer primitives: AggregateRoot, ValueObject, DomainError."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, ClassVar


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class AggregateRoot:
    """Base class for aggregate roots. Holds identity + domain events."""

    id: uuid.UUID = field(default_factory=uuid.uuid4)
    created_at: datetime = field(default_factory=_now)
    updated_at: datetime = field(default_factory=_now)
    _domain_events: list[DomainEvent] = field(default_factory=list, init=False, repr=False)

    def record_event(self, event: DomainEvent) -> None:
        self._domain_events.append(event)
        self.updated_at = _now()

    def pull_events(self) -> list[DomainEvent]:
        events = list(self._domain_events)
        self._domain_events.clear()
        return events


@dataclass(frozen=True)
class ValueObject:
    """Marker / base for value objects.

    Subclasses should be frozen dataclasses; the marker provides discoverability
    for type checks and serialization helpers.
    """

    def as_dict(self) -> dict[str, Any]:
        from dataclasses import asdict  # local import to avoid cycles

        return asdict(self)


@dataclass(frozen=True)
class DomainEvent:
    """Base domain event payload."""

    event_id: uuid.UUID = field(default_factory=uuid.uuid4)
    occurred_at: datetime = field(default_factory=_now)
    event_type: ClassVar[str] = "domain.event"

    def envelope(self) -> dict[str, Any]:
        return {
            "event_id": str(self.event_id),
            "occurred_at": self.occurred_at.isoformat(),
            "type": self.event_type,
            "payload": self.as_dict(),
        }

    def as_dict(self) -> dict[str, Any]:
        from dataclasses import asdict

        return asdict(self)


class DomainError(Exception):
    """Base class for all domain-rule violations.

    Code is stable for translation to API error responses. Message is human-readable.
    """

    code: str = "DOMAIN_ERROR"
    http_status: int = 400

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ValidationError(DomainError):
    code = "VALIDATION_ERROR"
    http_status = 422


class NotFoundError(DomainError):
    code = "NOT_FOUND"
    http_status = 404


class ConflictError(DomainError):
    code = "CONFLICT"
    http_status = 409

    def __init__(
        self,
        message: str,
        *,
        code: str = "CONFLICT",
        details: dict[str, Any] | None = None,
    ) -> None:
        # Allow per-instance sub-codes (e.g. ALREADY_TERMINAL) so callers
        # can discriminate conflict causes without subclass proliferation.
        # The class-level `code` stays the default; instance code wins in
        # as_dict() and HTTP responses.
        super().__init__(message, details=details)
        self.code = code


class IllegalStateTransition(DomainError):
    """Raised when an aggregate attempts an illegal status migration."""

    code = "ILLEGAL_STATE_TRANSITION"
    http_status = 409


class ScoreOutOfRange(DomainError):
    code = "SCORE_OUT_OF_RANGE"
    http_status = 422


class SecurityError(DomainError):
    code = "SECURITY_ERROR"
    http_status = 400


class ExternalDependencyError(DomainError):
    code = "EXTERNAL_DEPENDENCY_ERROR"
    http_status = 502


class WebFetchChallengeError(ExternalDependencyError):
    """The upstream returned an anti-bot / verification page instead of content.

    Raised by ``WebFetcher`` when extracted text contains well-known challenge
    markers (WeChat's "环境异常" gate, Cloudflare's "Just a moment", generic
    captcha pages, etc.). The ``ImportMaterialHandler`` catch-all promotes this
    into ``material.import_error`` so the frontend can show an actionable
    message instead of silently storing validation-page text as content.
    """

    code = "WEB_FETCH_CHALLENGE"
    http_status = 502

    def __init__(
        self,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            "上游返回反爬验证码,建议手动复制正文后用 Markdown 导入",
            details=details,
        )
