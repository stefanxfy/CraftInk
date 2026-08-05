"""Knowledge material domain (US3)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Optional

from app.domain.shared.aggregate import AggregateRoot, ValueObject
from app.domain.shared.errors import (
    IllegalStateTransition,
    ValidationError,
)


class MaterialType(str, Enum):
    MARKDOWN = "MARKDOWN"
    WEB = "WEB"
    PROJECT = "PROJECT"


class MaterialStatus(str, Enum):
    IMPORTING = "IMPORTING"
    READY = "READY"
    FAILED = "FAILED"
    ARCHIVED = "ARCHIVED"


MATERIAL_TRANSITIONS = {
    "IMPORTING": frozenset({"READY", "FAILED"}),
    "READY": frozenset({"FAILED", "ARCHIVED", "IMPORTING"}),
    "FAILED": frozenset({"IMPORTING", "ARCHIVED"}),
    "ARCHIVED": frozenset({"READY"}),  # restored via Material.restore()
}


def _now_iso() -> str:
    return datetime.utcnow().isoformat()


@dataclass(frozen=True)
class WebSource(ValueObject):
    source_url: str
    fetched_at: str
    archived_html_path: Optional[str] = None
    archive_hash: Optional[str] = None


@dataclass
class MaterialChunk(AggregateRoot):
    material_id: uuid.UUID = field(default_factory=uuid.uuid4)
    ordinal: int = 0
    content_md: str = ""
    token_count: int = 0
    chunk_metadata: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.ordinal < 0:
            raise ValidationError("ordinal must be >= 0")
        if self.token_count < 0:
            raise ValidationError("token_count must be >= 0")
        if not isinstance(self.chunk_metadata, dict):
            raise ValidationError("chunk_metadata must be a dict")


@dataclass
class Material(AggregateRoot):
    name: str = ""
    material_type: str = "MARKDOWN"
    directory_id: Optional[uuid.UUID] = None
    status: str = "IMPORTING"
    tags: list[str] = field(default_factory=list)
    source_task_id: Optional[uuid.UUID] = None
    import_error: Optional[dict[str, Any]] = None
    retry_count: int = 0
    payload_cache: Optional[dict[str, Any]] = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValidationError("name is required")
        if self.material_type not in MaterialType.__members__:
            raise ValidationError(f"material_type must be one of {[t.name for t in MaterialType]}")

    def mark_importing(self) -> None:
        self._transition("IMPORTING")

    def mark_ready(self) -> None:
        self._transition("READY")

    def mark_failed(self, error: dict[str, Any]) -> None:
        self.import_error = error
        self._transition("FAILED")

    def archive(self) -> None:
        self._transition("ARCHIVED")

    def restore(self) -> None:
        """ARCHIVED → READY.

        Reverses archive(): flips status back to READY without touching
        chunks/embeddings/bm25_terms (they're preserved on disk), so the
        next retrieval will surface this material again automatically.
        No reimport; no retry_count bump.

        Guarded to ARCHIVED only — without this check, the state machine's
        general rule (e.g. IMPORTING→READY) would let restore() be called
        from non-archived states, which would mask operator intent ("I want
        to unarchive this, not just mark it ready").
        """
        if self.status != "ARCHIVED":
            raise IllegalStateTransition(
                f"restore only allowed on ARCHIVED materials",
                details={"from": self.status, "to": "READY", "allowed": ["ARCHIVED"]},
            )
        self._transition("READY")

    def retry_import(self) -> None:
        if self.status != "FAILED":
            raise IllegalStateTransition("retry only allowed on FAILED")
        self.retry_count += 1
        self.import_error = None
        self._transition("IMPORTING")

    def can_retry(self, max_retries: int = 3) -> bool:
        return self.status == "FAILED" and self.retry_count < max_retries

    def _transition(self, target: str) -> None:
        allowed = MATERIAL_TRANSITIONS.get(self.status, frozenset())
        if target not in allowed:
            raise IllegalStateTransition(
                f"material cannot transition from {self.status} to {target}",
                details={"from": self.status, "to": target, "allowed": sorted(allowed)},
            )
        self.status = target


@dataclass
class Directory(AggregateRoot):
    name: str = ""
    parent_id: Optional[uuid.UUID] = None
    path: str = "/"

    def __post_init__(self) -> None:
        if not self.name:
            raise ValidationError("directory name is required")


@dataclass(frozen=True)
class MaterialImportResult(ValueObject):
    material_id: uuid.UUID
    chunks: int
    error: Optional[str] = None


@dataclass(frozen=True)
class FetchedPage(ValueObject):
    """Outcome of WebFetcher.fetch (T078)."""
    source_url: str
    final_url: str
    title: str
    content_md: str
    content_type: str = ""
    raw_html: str = ""


@dataclass(frozen=True)
class ProjectExtraction(ValueObject):
    """Outcome of ProjectParser.parse (T079)."""
    name: str
    content_md: str
    file_count: int = 0
    truncated: bool = False
