"""LlmProviderConfig domain entity (T132 / FR-022 / FR-022a / FR-022b).

The `api_key_ciphertext` is opaque to consumers; the entity itself enforces
non-empty display name, base URL parsing, and store-time rules.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from app.domain.shared.aggregate import AggregateRoot
from app.domain.shared.errors import ValidationError


@dataclass
class LlmProviderConfig(AggregateRoot):
    display_name: str = ""
    preset_key: Optional[str] = None  # MINIMAX / GLM / CUSTOM
    base_url: str = ""
    api_key_ciphertext: str = ""
    model_name: str = ""
    temperature: float = 0.7
    max_tokens: int = 2048
    timeout_seconds: int = 60
    allow_private_network: bool = False
    # GLM-family thinking toggle (CoT). Default ON; admin's
    # responsibility to disable on non-reasoning models. Mirrors the
    # ``thinking_enabled`` column added in
    # ``alembic/versions/0006_add_thinking_enabled.py``.
    thinking_enabled: bool = True
    is_active: bool = True
    last_connected_at: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.display_name or len(self.display_name) > 120:
            raise ValidationError("display_name must be 1..120 chars")
        if self.preset_key is not None and self.preset_key not in {"MINIMAX", "GLM", "CUSTOM"}:
            raise ValidationError(
                f"preset_key must be one of MINIMAX/GLM/CUSTOM (got {self.preset_key})"
            )
        if not self.base_url or not self.base_url.startswith(("http://", "https://")):
            raise ValidationError("base_url must be http(s)://...", details={"base_url": self.base_url})
        if not self.api_key_ciphertext:
            raise ValidationError("api_key_ciphertext is required")
        if not self.model_name:
            raise ValidationError("model_name is required")
        if not (0.0 <= self.temperature <= 2.0):
            raise ValidationError("temperature must be 0.0..2.0")
        if not (8 <= self.max_tokens <= 32_768):
            raise ValidationError("max_tokens must be 8..32768")
        if not (1 <= self.timeout_seconds <= 600):
            raise ValidationError("timeout_seconds must be 1..600")
