"""Style domain package."""
from .style import (
    StyleCreatedEvent,
    StyleDeletedEvent,
    StyleDescription,
    StyleUpdatedEvent,
    WritingStyle,
)

__all__ = [
    # value objects
    "StyleDescription",
    # aggregates
    "WritingStyle",
    # events
    "StyleCreatedEvent",
    "StyleUpdatedEvent",
    "StyleDeletedEvent",
]
