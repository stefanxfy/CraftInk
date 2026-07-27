"""Light-weight aggregate primitives shared by domain entities."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True, kw_only=True)
class DomainEvent:
    """Domain event payload. Frozen so child events can stay frozen too."""

    event_id: uuid.UUID = field(default_factory=uuid.uuid4)
    occurred_at: datetime = field(default_factory=_now)
    event_type: str = "domain.event"

    def as_dict(self) -> dict:
        from dataclasses import asdict

        return asdict(self)


@dataclass(kw_only=True)
class AggregateRoot:
    """Marker base class for aggregate roots.

    Subclasses should override `__post_init__` for invariant enforcement and
    use `record_event` to publish domain events.

    `kw_only=True` allows subclasses to declare required (non-default) fields
    after the inherited defaulted fields (id/created_at/updated_at) without
    violating the dataclass "no positional arg after default" rule.
    """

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


@dataclass(frozen=True, kw_only=True)
class ValueObject:
    """Marker base class for value objects."""

    def as_dict(self) -> dict:
        from dataclasses import asdict

        return asdict(self)
