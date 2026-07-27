"""Module-level event publisher singleton.

The WebSocket transport subscribes to topics like `task:{task_id}` and fans
them out across open connections. We deliberately use the in-process publisher
for MVP — Redis pub/sub is a later optimisation (separate code path).
"""
from __future__ import annotations

from app.application.ports.event_publisher import InMemoryEventPublisher


publisher = InMemoryEventPublisher()
