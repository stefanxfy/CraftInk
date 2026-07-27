"""WebSearchProviderConfig domain entity.

Mirrors ``LlmProviderConfig``'s shape: ``api_key_ciphertext`` is opaque to
consumers (AES-GCM via :class:`ApiKeyCipher`); the entity enforces non-empty
display name, preset / base_url / count / timeout / priority validity at
construction time.

Differences vs the LLM counterpart:
  * ``count_default`` / ``timeout_seconds`` / ``freshness`` replace the
    LLM's temperature / max_tokens / thinking toggle.
  * ``priority`` (0 = default / highest) is NEW — drives the
    :class:`WebSearchOrchestrator` failover order; the LLM provider has no
    failover (single provider per task).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from app.domain.shared.aggregate import AggregateRoot
from app.domain.shared.errors import ValidationError

_ALLOWED_PRESETS = {"BOCHA", "TAVILY"}
# Bocha freshness values (Tavily ignores this field). See official example:
# oneDay / oneWeek / oneMonth / oneYear / noLimit.
_ALLOWED_FRESHNESS = {"noLimit", "oneDay", "oneWeek", "oneMonth", "oneYear"}


@dataclass(kw_only=True)
class WebSearchProviderConfig(AggregateRoot):
    display_name: str = ""
    preset_key: Optional[str] = None  # BOCHA / TAVILY
    base_url: str = ""
    api_key_ciphertext: str = ""
    # Number of results returned per search (1..20).
    count_default: int = 8
    # Per-search timeout in seconds (1..120).
    timeout_seconds: int = 30
    # Bocha time-range filter (Tavily ignores). None = provider default.
    freshness: Optional[str] = None
    is_active: bool = True
    # Failover order: 0 = default / highest. Orchestrator walks active
    # providers in ascending priority; first success wins, failures fall
    # through to the next enabled provider.
    priority: int = 0
    last_connected_at: Optional[datetime] = None

    def __post_init__(self) -> None:
        if not self.display_name or len(self.display_name) > 120:
            raise ValidationError("display_name must be 1..120 chars")
        if self.preset_key is not None and self.preset_key not in _ALLOWED_PRESETS:
            raise ValidationError(
                f"preset_key must be one of BOCHA/TAVILY (got {self.preset_key})"
            )
        # base_url optional: when empty the factory fills the preset's
        # default_base_url at build time (so a vendor URL change lands via a
        # preset update in one place, not per-provider edits). Validate format
        # only when the admin actually provided one.
        if self.base_url and not self.base_url.startswith(("http://", "https://")):
            raise ValidationError(
                "base_url must be http(s)://... (or empty for the preset default)",
                details={"base_url": self.base_url},
            )
        if not self.api_key_ciphertext:
            raise ValidationError("api_key_ciphertext is required")
        if not (1 <= self.count_default <= 20):
            raise ValidationError("count_default must be 1..20")
        if not (1 <= self.timeout_seconds <= 120):
            raise ValidationError("timeout_seconds must be 1..120")
        if self.priority < 0:
            raise ValidationError("priority must be >= 0")
        if self.freshness is not None and self.freshness not in _ALLOWED_FRESHNESS:
            raise ValidationError(
                f"freshness must be one of {sorted(_ALLOWED_FRESHNESS)} or None "
                f"(got {self.freshness})"
            )
