"""Paragraph domain entity (article paragraph).

Lives under ``article/`` because Paragraph is a sub-aggregate of ArticleVersion.
Previously lived in ``citation/`` (the citation domain), but per-phase-2 cleanup
paragraph-level chunk citations are gone — articles only carry article-level
``selected_material_ids`` — so Paragraph was migrated to its semantic home.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from app.domain.shared.aggregate import AggregateRoot
from app.domain.shared.errors import ValidationError


@dataclass
class Paragraph(AggregateRoot):
    article_version_id: uuid.UUID = field(default_factory=uuid.uuid4)
    paragraph_id: str = ""
    ordinal: int = 0
    content_md: str = ""

    def __post_init__(self) -> None:
        if not self.paragraph_id:
            raise ValidationError("paragraph_id is required")
        if self.ordinal < 0:
            raise ValidationError("ordinal must be >= 0")