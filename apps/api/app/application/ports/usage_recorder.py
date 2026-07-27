"""Usage recorder port — collected via Celery signals or LangGraph nodes.

Two responsibilities:
1. **Persist** a per-call ``UsageMetric`` row (one row per provider
   response) — used by the Celery ``task_postrun`` signal handler.
2. **Normalize** the provider-specific response shape (OpenAI /
   Anthropic / MiniMax / GLM) into our canonical ``UsageMetric`` so
   aggregation stays dialect-agnostic (FR-024 / SC-009 ≤5% drift).
"""
from __future__ import annotations

import uuid
from typing import Any, Protocol

from app.domain.task.usage_metric import UsageMetric


class UsageRecorder(Protocol):
    async def record(self, metric: UsageMetric) -> None: ...
    async def aggregate_for_task(self, task_id: uuid.UUID) -> UsageMetric: ...
    def normalize(
        self,
        *,
        run_id: uuid.UUID,
        provider_name: str,
        response: dict[str, Any],
        elapsed_ms: int = 0,
        model_name: str = "",
    ) -> UsageMetric:
        """Translate a raw provider response into a canonical ``UsageMetric``.

        The returned instance is *not* persisted — callers decide when to
        ``record()``. Provider dialects supported:

        - ``openai`` / ``minimax`` / ``glm`` — OpenAI-shaped
          ``{"usage": {"prompt_tokens", "completion_tokens", "total_tokens"}}``
        - ``anthropic`` — Anthropic-shaped
          ``{"usage": {"input_tokens", "output_tokens"}}``

        Unknown providers fall back to canonical-key lookup
        (``prompt_tokens`` / ``completion_tokens`` / ``total_tokens``).
        """
        ...
