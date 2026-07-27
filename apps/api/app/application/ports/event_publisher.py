"""Event publisher port — fan-out to WebSocket subscribers."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any, Awaitable, Callable, Protocol

EventHandler = Callable[[dict[str, Any]], Awaitable[None]]


class EventPublisher(Protocol):
    async def publish(self, topic: str, envelope: dict[str, Any]) -> None: ...
    def subscribe(self, topic: str, handler: EventHandler) -> None: ...
    def unsubscribe(self, topic: str, handler: EventHandler) -> None: ...


class InMemoryEventPublisher:
    """In-process fan-out; sufficient for `SPEC dev` (single-process WebSocket)."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self._lock = asyncio.Lock()

    async def publish(self, topic: str, envelope: dict[str, Any]) -> None:
        async with self._lock:
            handlers = list(self._handlers.get(topic, []))
        for handler in handlers:
            await handler(envelope)

    def subscribe(self, topic: str, handler: EventHandler) -> None:
        self._handlers[topic].append(handler)

    def unsubscribe(self, topic: str, handler: EventHandler) -> None:
        if handler in self._handlers.get(topic, []):
            self._handlers[topic].remove(handler)
