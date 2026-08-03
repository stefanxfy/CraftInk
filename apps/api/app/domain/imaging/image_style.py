"""ImageStyle domain entity — 文生图风格模板 (migration 0024).

One row = one reusable text-to-image prompt template (name + purpose +
complete prompt + optional aspect_ratio). Pure config CRUD; not wired into the
image-generation API yet (that's a later step).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.domain.shared.aggregate import AggregateRoot
from app.domain.shared.errors import ValidationError


VALID_PURPOSES = ("COVER", "BODY", "GENERAL")


@dataclass
class ImageStyle(AggregateRoot):
    """A reusable image-generation prompt template.

    purpose: COVER (封面图) / BODY (正文图) / GENERAL (通用).
    prompt: a complete prompt (no placeholders; later a step will have the AI
        expand it into a subject-bearing prompt before calling image gen).
    aspect_ratio: optional default size (e.g. "16:9"); None = decide at gen time.
    """

    name: str = ""
    purpose: str = "GENERAL"  # COVER / BODY / GENERAL
    prompt: str = ""
    aspect_ratio: Optional[str] = None
    is_active: bool = True

    def __post_init__(self) -> None:
        if not self.name or len(self.name) > 120:
            raise ValidationError("name must be 1..120 chars")
        if self.purpose not in VALID_PURPOSES:
            raise ValidationError(
                f"purpose must be one of {VALID_PURPOSES} (got {self.purpose})"
            )
        if not self.prompt:
            raise ValidationError("prompt is required")


__all__ = ["ImageStyle", "VALID_PURPOSES"]
