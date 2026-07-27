"""Prompt configuration commands (Settings → 提示词配置).

Four handlers:

  - :class:`ListPromptsHandler` — list all 6 keys with metadata + a
    preview of the current text. Does NOT include ``text`` so the
    listing endpoint can render without redacting.
  - :class:`GetPromptHandler` — return full detail (text + default +
    risk_level + updated_at) for one key; the Drawer fetches this on
    open.
  - :class:`UpdatePromptHandler` — validate + persist + write through
    to the in-process cache. Raises
    ``ValidationError(ADVANCED_PROMPT_REQUIRES_CONFIRMATION)`` when an
    advanced (Schema description) key is saved without acknowledgement.
  - :class:`RestorePromptHandler` — replace the row with the registry
    default + clear the cache entry.

The route layer keeps the ``{"data": ...}`` envelope and HTTP status
codes; the handlers return dataclasses.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

from app.adapters.persistence.prompt_repository import PromptRepositoryImpl
from app.domain.shared.errors import NotFoundError, ValidationError
from app.infrastructure.prompts.cache import cache
from app.infrastructure.prompts.registry import (
    get_spec,
    restore_default,
)

logger = logging.getLogger(__name__)


# ---------- List ----------


@dataclass
class ListPromptsCommand:
    __test__ = False  # not a pytest test class


@dataclass
class ListPromptsResult:
    items: list[dict[str, Any]]


class ListPromptsHandler:
    __test__ = False

    def __init__(self, *, repo: PromptRepositoryImpl) -> None:
        self._repo = repo

    async def execute(self, cmd: ListPromptsCommand) -> ListPromptsResult:  # noqa: ARG002
        rows = await self._repo.list_all()
        updated_at_by_key: dict[str, Optional[str]] = {
            row.key: row.updated_at.isoformat() if row.updated_at else None for row in rows
        }
        # Build the public view from the registry (NOT from the DB
        # rows), so the listing shape is stable even when the table is
        # empty — admins always see all 6 keys, with ``updated_at=null``
        # marking never-edited rows.
        from app.infrastructure.prompts.registry import public_view

        items = public_view(updated_at_by_key=updated_at_by_key)
        return ListPromptsResult(items=items)


# ---------- Get ----------


@dataclass
class GetPromptCommand:
    key: str
    __test__ = False


@dataclass
class GetPromptResult:
    key: str
    text: str
    default: str
    risk_level: str
    description: str
    updated_at: Optional[str]


class GetPromptHandler:
    __test__ = False

    def __init__(self, *, repo: PromptRepositoryImpl) -> None:
        self._repo = repo

    async def execute(self, cmd: GetPromptCommand) -> GetPromptResult:
        spec = get_spec(cmd.key)
        if spec is None:
            raise NotFoundError(
                "unknown prompt key",
                details={"key": cmd.key},
            )
        # The DB row is the source of truth for what the Drawer shows —
        # NOT ``cache.get()``. The cache is an in-process mirror of the
        # DB; if the lifespan/warm-up load ever fails, ``cache.get``
        # silently falls back to the registry default and would mask a
        # real save (this is exactly how the "saved, then lost after
        # restart" bug manifested). Reading the row directly means a
        # persisted edit is always shown regardless of cache state.
        row = await self._repo.get(cmd.key)
        if row is not None:
            vj = row.value_json or {}
            row_text = vj.get("text")
            text = (
                row_text
                if isinstance(row_text, str) and row_text
                else cache.get(cmd.key)
            )
            updated_at = row.updated_at.isoformat() if row.updated_at else None
        else:
            # Never edited — show the registry default. ``cache.get``
            # returns the default on a miss, which is what we want here.
            text = cache.get(cmd.key)
            updated_at = None
        return GetPromptResult(
            key=spec.key,
            text=text,
            default=spec.default,
            risk_level=spec.risk_level,
            description=spec.description,
            updated_at=updated_at,
        )


# ---------- Update ----------


@dataclass
class UpdatePromptCommand:
    key: str
    text: str
    acknowledge_risk: bool = False
    __test__ = False


@dataclass
class UpdatePromptResult:
    key: str
    text: str
    updated_at: Optional[str]


class UpdatePromptHandler:
    __test__ = False

    def __init__(self, *, repo: PromptRepositoryImpl) -> None:
        self._repo = repo

    async def execute(self, cmd: UpdatePromptCommand) -> UpdatePromptResult:
        spec = get_spec(cmd.key)
        if spec is None:
            raise NotFoundError(
                "unknown prompt key",
                details={"key": cmd.key},
            )

        # Type / non-empty check.
        if not isinstance(cmd.text, str) or not cmd.text:
            raise ValidationError(
                "text must be a non-empty string",
                details={"received_type": type(cmd.text).__name__},
            )

        # Advanced gate: schema descriptions change the JSON Schema the
        # LLM sees — force an explicit acknowledgement so a fat-finger
        # save doesn't break the whole pipeline.
        if spec.risk_level == "advanced" and not cmd.acknowledge_risk:
            raise ValidationError(
                "advanced prompt (Schema description) requires explicit acknowledge_risk=true",
                details={
                    "code": "ADVANCED_PROMPT_REQUIRES_CONFIRMATION",
                    "key": cmd.key,
                    "risk_level": spec.risk_level,
                },
            )

        # Persist + write through the cache. Order: DB first, then
        # cache — if the DB write raises, the cache stays consistent.
        row = await self._repo.upsert(
            key=spec.key,
            text=cmd.text,
            description=spec.description,
        )
        cache.set_text(spec.key, cmd.text)

        logger.info(
            "prompt_config updated: key=%s risk=%s",
            spec.key,
            spec.risk_level,
        )

        return UpdatePromptResult(
            key=spec.key,
            text=cmd.text,
            updated_at=row.updated_at.isoformat() if row.updated_at else None,
        )


# ---------- Restore ----------


@dataclass
class RestorePromptCommand:
    key: str
    __test__ = False


@dataclass
class RestorePromptResult:
    key: str
    text: str
    updated_at: Optional[str]


class RestorePromptHandler:
    __test__ = False

    def __init__(self, *, repo: PromptRepositoryImpl) -> None:
        self._repo = repo

    async def execute(self, cmd: RestorePromptCommand) -> RestorePromptResult:
        spec = get_spec(cmd.key)
        if spec is None:
            raise NotFoundError(
                "unknown prompt key",
                details={"key": cmd.key},
            )
        default_text = restore_default(cmd.key)
        row = await self._repo.upsert(
            key=spec.key,
            text=default_text,
            description=spec.description,
        )
        cache.set_text(spec.key, default_text)

        logger.info("prompt_config restored to default: key=%s", spec.key)

        return RestorePromptResult(
            key=spec.key,
            text=default_text,
            updated_at=row.updated_at.isoformat() if row.updated_at else None,
        )


__all__ = [
    "ListPromptsCommand",
    "ListPromptsHandler",
    "ListPromptsResult",
    "GetPromptCommand",
    "GetPromptHandler",
    "GetPromptResult",
    "UpdatePromptCommand",
    "UpdatePromptHandler",
    "UpdatePromptResult",
    "RestorePromptCommand",
    "RestorePromptHandler",
    "RestorePromptResult",
]
