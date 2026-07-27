"""Paragraph domain entity (article paragraph).

Historically this package also held ``ParagraphCitation`` (FR-011 paragraph↔
chunk linkage) + ``CitationSourceType``, but citation tracking was removed —
articles no longer record per-paragraph chunk citations. Only ``Paragraph``
remains; the package/file name ``citation`` is retained to avoid a sweeping
import rename across the graph nodes, repos, and tests.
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
